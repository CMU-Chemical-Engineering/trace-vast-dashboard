#!/usr/bin/env python3
"""
One-off cleanup: delete one user's stale scratch files under one directory.

"Stale" uses the daily purge's rule: more than [purge] max_age_days (default
30) since creation, by VAST Catalog creation_time. Only files the Catalog
lists for --owner under --path are touched. Before each unlink, the file is
checked on disk in the same way as scratch_purge.py: the parent directories
are opened with O_NOFOLLOW, it must be a regular file, and its ctime must match
the Catalog. One check is added here: the file's uid on disk must equal the
Catalog uid.

Dry run by default. Nothing is deleted without --delete.

  # on a host with /trace mounted and Catalog access
  sudo scratch_purge_user.py --owner muchuan2 --path /trace/scratch/shen            # dry run
  sudo scratch_purge_user.py --owner muchuan2 --path /trace/scratch/shen --delete

  # tracevm01-06 have no route to VMS: query on a host that has one, then copy the file
  scratch_purge_user.py --owner muchuan2 --path /trace/scratch/shen --dump-catalog rows.json
  sudo scratch_purge_user.py --owner muchuan2 --path /trace/scratch/shen --catalog-file rows.json --delete

Deleting needs root on a host without root squash on /trace (tracevm01-06),
or muchuan2's own account on any host. Uses the same config and env as
scratch_purge.py (TRACE_API_PASSWORD, [catalog] settings, [purge] local_root).
"""

import argparse
import configparser
import csv
import json
import logging
import os
import pwd
import stat
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scratch_purge as sp  # noqa: E402

log = logging.getLogger('scratch_purge_user')


def owner_uid(owner):
    try:
        return pwd.getpwnam(owner).pw_uid
    except KeyError:
        return None


def is_owner(row, owner, uid):
    if owner in (row.get('owner_name'), row.get('login_name')):
        return True
    return uid is not None and row.get('uid') == uid


def select(rows, owner, path, now, max_age):
    """Rows owned by `owner`, under `path`, more than max_age since creation."""
    uid = owner_uid(owner)
    root = path.rstrip('/') + '/'
    out = []
    for r in rows:
        full = r['parent_path'] + r['name']
        if not full.startswith(root) or not is_owner(r, owner, uid):
            continue
        created = sp.parse_catalog_time(r['creation_time'])
        if created + max_age >= now:
            continue
        out.append({
            'path': full, 'owner': owner, 'uid': r.get('uid', uid), 'size': r.get('size') or 0,
            'created': created,
            'ctime': sp.parse_catalog_time(r['ctime']) if r.get('ctime') else None,
        })
    return sorted(out, key=lambda i: i['path'])


def check_and_delete(items, catalog_root, local_root, dry_run, log_fh):
    """Per-file checks and unlink. Sets item['status'] (and 'reason' on skips)."""
    stats = Counter()
    root_fd = os.open(local_root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for item in items:
            parts = sp.rel_parts(item['path'], catalog_root)
            if not parts:
                item.update(status='skipped', reason='bad path component')
            else:
                try:
                    pfd = sp.open_parent(root_fd, parts[:-1])
                except FileNotFoundError:
                    item['status'] = 'gone'
                except OSError as e:
                    item.update(status='skipped', reason=f'parent path not a plain directory: {e}')
                else:
                    try:
                        _check_one(item, parts[-1], pfd, dry_run)
                    finally:
                        os.close(pfd)
            s = item['status']
            stats[s] += 1
            if s in ('deleted', 'would_delete'):
                stats[s + '_bytes'] += item['size']
            if s == 'deleted':
                log_fh.write(f"{datetime.now(timezone.utc).isoformat()}\t{item['owner']}\t{item['size']}\t"
                             f"{item['created'].isoformat()}\t"
                             f"{sp.printable(os.path.join(local_root, *parts))}\n")
            elif s == 'skipped':
                log.warning("SKIP %s: %s", sp.printable(item['path']), item['reason'])
    finally:
        os.close(root_fd)
    return stats


def _check_one(item, name, pfd, dry_run):
    try:
        st = os.stat(name, dir_fd=pfd, follow_symlinks=False)
    except FileNotFoundError:
        item['status'] = 'gone'
        return
    except OSError as e:
        item.update(status='skipped', reason=f'stat failed: {e}')
        return
    if stat.S_ISREG(st.st_mode) and item['uid'] is not None and st.st_uid != item['uid']:
        item.update(status='skipped', reason=f'owner changed on disk (uid {st.st_uid})')
        return
    result = sp._delete_one(item, name, pfd, dry_run)
    if result in ('gone', 'would_delete', 'deleted'):
        item['status'] = result
    else:
        item.update(status='skipped', reason=result)


def open_new(path):
    """Create `path` for writing; never follows a symlink or reuses an existing file (runs as root)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    return os.fdopen(fd, 'w', newline='')


def open_append(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    return os.fdopen(fd, 'a')


def write_list(path, items):
    with open_new(path) as fh:
        w = csv.writer(fh)
        w.writerow(['status', 'path', 'owner', 'size_bytes', 'created', 'reason'])
        for i in items:
            w.writerow([i.get('status', ''), sp.printable(i['path']), i['owner'], i['size'],
                        i['created'].isoformat(), i.get('reason', '')])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--config', default='/etc/scratch-purge/scratch-purge.ini')
    p.add_argument('--owner', required=True, help='Only files owned by this user')
    p.add_argument('--path', required=True, help='Catalog path to clean, e.g. /trace/scratch/shen')
    p.add_argument('--days', type=int, help='Override [purge] max_age_days')
    p.add_argument('--delete', action='store_true', help='Actually delete (default: dry run)')
    p.add_argument('--catalog-file', help='Read Catalog rows from this JSON file instead of the API')
    p.add_argument('--dump-catalog', metavar='FILE', help="Write the owner's stale Catalog rows to FILE and exit")
    p.add_argument('--list-out', metavar='FILE', help='CSV of every file and its result; must not '
                   'exist (default: <state_dir>/cleanup_<owner>_<timestamp>.csv)')
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

    cfg = configparser.ConfigParser()
    if not cfg.read(args.config):
        p.error(f'cannot read config {args.config}')
    catalog_root = cfg.get('catalog', 'catalog_root').rstrip('/')
    local_root = cfg.get('purge', 'local_root', fallback='').rstrip('/')
    path = args.path.rstrip('/')
    if path != catalog_root and not path.startswith(catalog_root + '/'):
        p.error(f'--path {path} is not under [catalog] catalog_root {catalog_root}')
    days = args.days if args.days is not None else cfg.getint('purge', 'max_age_days', fallback=30)
    if days < 30:
        p.error('--days below 30 is shorter than the scratch policy; refusing')
    max_age = timedelta(days=days)
    now = datetime.now(timezone.utc)
    state_dir = cfg.get('purge', 'state_dir', fallback='/var/lib/scratch-purge')

    if args.catalog_file:
        with open(args.catalog_file) as fh:
            rows = json.load(fh)
        log.info('Loaded %d rows from %s', len(rows), args.catalog_file)
    else:
        rows = sp.catalog_query(cfg, path, now - max_age)
    uid = owner_uid(args.owner)

    if args.dump_catalog:
        keep = [r for r in rows if is_owner(r, args.owner, uid)]
        with open_new(args.dump_catalog) as fh:
            json.dump(keep, fh)
        log.info('Wrote %d rows for %s to %s', len(keep), args.owner, args.dump_catalog)
        return 0

    items = select(rows, args.owner, path, now, max_age)
    total = sum(i['size'] for i in items)
    log.info('%d file(s), %s, owned by %s under %s are more than %d days old',
             len(items), sp.fmt_bytes(total), args.owner, path, days)

    dry_run = not args.delete
    if not local_root:
        if not dry_run:
            p.error('[purge] local_root is blank (scratch not mounted here); cannot delete')
        for i in items:
            i['status'] = 'would_delete'
        stats = Counter(would_delete=len(items), would_delete_bytes=total)
        log.info('Catalog-only: files not checked on disk')
    else:
        if not os.path.isdir(local_root):
            raise SystemExit(f'local_root {local_root} is not a directory (mount missing?)')
        log_path = os.path.join(state_dir, f'cleanup_{args.owner}.tsv')
        with (open_append(log_path) if not dry_run else open(os.devnull, 'a')) as log_fh:
            stats = check_and_delete(items, catalog_root, local_root, dry_run, log_fh)
        if not dry_run:
            log.info('Deletion log: %s', log_path)

    out = args.list_out or os.path.join(
        state_dir, f"cleanup_{args.owner}_{now.strftime('%Y%m%dT%H%M%SZ')}{'_dryrun' if dry_run else ''}.csv")
    write_list(out, items)
    log.info('%s: %s', 'DRY RUN' if dry_run else 'DELETE',
             {k: (sp.fmt_bytes(v) if k.endswith('_bytes') else v) for k, v in sorted(stats.items())})
    log.info('File list: %s', out)
    return 1 if stats.get('skipped') else 0


if __name__ == '__main__':
    sys.exit(main())
