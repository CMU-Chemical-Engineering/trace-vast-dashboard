#!/usr/bin/env python3
"""
Purge scratch files more than N days (default 30) after creation, and email a
report of what was deleted today and what will be deleted tomorrow.

Creation time comes from the VAST Catalog (VMS API bigcatalogconfig/query_data):
NFSv3 has no birth time and st_ctime resets on chmod/chown/rename, so the
filesystem can't answer "how old is this file".

Runs once a day at [purge] run_hour (default 02:00, [report] timezone) from a
systemd timer. The timer also fires an hour later, because systemd skips 02:00
on the spring-forward DST day; a run that finds today's run already done exits.
Each run:
  1. Query the Catalog for files that will be past max_age_days by the next run.
  2. Delete files more than max_age_days past creation (unless --dry-run or
     [purge] delete = false), after re-checking each one on disk.
  3. Save the report under [purge] state_dir/reports/ and email it (unless
     [report] email = false): "today" = files this run deleted (or tried to),
     "tomorrow" = files the next run will delete.
  4. Save the full file list as reports/deletion_list_YYYY-MM-DD.csv.gz (one
     row per file, with a status column) plus a small .json summary, and, if
     [upload] enabled = true, sftp them and the report to the dashboard host.

Ages are exact: a file created at T is deleted by the first run after
T + max_age_days*24h.

Safety checks before each unlink:
  - every directory from [purge] local_root down is opened with O_NOFOLLOW and
    the file is checked/unlinked relative to that open directory, so a
    directory swapped for a symlink (even mid-run) can't steer root elsewhere
  - it is a regular file (never directories or symlinks)
  - on-disk st_ctime matches the Catalog ctime within 1 ms; otherwise the file
    changed or was replaced after the Catalog snapshot, so it is skipped and
    re-evaluated after the next snapshot

Standalone: Python 3.9+ standard library only, so it runs on any NFS client.

Usage:
    scratch_purge.py --config /etc/scratch-purge/scratch-purge.ini
    scratch_purge.py --config ... --dry-run --force-report --to rwalsh@andrew.cmu.edu
    scratch_purge.py --config ... --now 2026-12-31T02:00:00-05:00 --dry-run
    scratch_purge.py --config ... --dump-catalog rows.json     # query only
    scratch_purge.py --config ... --catalog-file rows.json     # use saved rows
    scratch_purge.py --config ... --dry-run --upload           # manual run, still upload

Config: see deploy/scratch-purge/scratch-purge.ini.example.
Environment: TRACE_API_PASSWORD (VMS password for [catalog] vms_user).
"""

import argparse
import base64
import configparser
import csv
import gzip
import json
import logging
import os
import smtplib
import ssl
import stat
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict, Counter
from datetime import datetime, timedelta, timezone, time as dtime
from email.message import EmailMessage
from zoneinfo import ZoneInfo

log = logging.getLogger('scratch_purge')

CATALOG_FIELDS = ['parent_path', 'name', 'size', 'owner_name', 'login_name', 'uid',
                  'creation_time', 'ctime']
CTIME_TOLERANCE_S = 0.001   # Catalog times are microsecond-precise, same as NFS stat


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def fmt_bytes(n):
    n = float(n or 0)
    for unit in ('B', 'KB', 'MB', 'GB', 'TB', 'PB'):
        if abs(n) < 1000 or unit == 'PB':
            return f"{n:.2f} {unit}" if unit != 'B' else f"{int(n)} B"
        n /= 1000


def parse_catalog_time(s):
    """Catalog timestamps are naive ISO strings in UTC."""
    return datetime.fromisoformat(s.rstrip('Z')).replace(tzinfo=timezone.utc)


def printable(path):
    """Escape control characters so one path is always one line."""
    return ''.join(c if c.isprintable() or c == ' ' else repr(c)[1:-1] for c in path)


_uid_names = {}


def uid_name(uid):
    """Local passwd name for a uid the Catalog couldn't name; the uid itself if unknown."""
    if uid not in _uid_names:
        import pwd
        try:
            _uid_names[uid] = pwd.getpwuid(uid).pw_name
        except (KeyError, TypeError):
            _uid_names[uid] = str(uid)
    return _uid_names[uid]


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------

def _catalog_opener(cfg):
    """urllib opener for VMS: TLS settings, optional proxy, never the environment's proxies."""
    # VMS has an InCommon certificate for its hostname, so verify against the
    # system CA store by default (vms_address must be the hostname, not the IP).
    # Optional: ca_bundle = path to a CA file; tls_verify = false as a last resort.
    if cfg.getboolean('catalog', 'tls_verify', fallback=True):
        ctx = ssl.create_default_context(cafile=cfg.get('catalog', 'ca_bundle', fallback='').strip() or None)
    else:
        log.warning("VMS TLS certificate is NOT verified ([catalog] tls_verify = false)")
        ctx = ssl._create_unverified_context()
    proxy = cfg.get('catalog', 'proxy', fallback='').strip()
    # An explicit (possibly empty) proxy map, so http(s)_proxy env vars are ignored.
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({'https': proxy} if proxy else {}),
        urllib.request.HTTPSHandler(context=ctx))


def catalog_query(cfg, path, created_before):
    """Yield Catalog rows (dicts) for FILEs under `path` created before `created_before`."""
    password = os.environ.get('TRACE_API_PASSWORD')
    if not password:
        raise RuntimeError("TRACE_API_PASSWORD env var not set")
    cred = base64.b64encode(f"{cfg.get('catalog', 'vms_user')}:{password}".encode()).decode()
    headers = {'Authorization': f'Basic {cred}', 'Accept': 'application/json'}
    timeout = cfg.getint('catalog', 'timeout', fallback=900)
    opener = _catalog_opener(cfg)

    url = (f"https://{cfg.get('catalog', 'vms_address')}/api/bigcatalogconfig/query_data/?"
           + urllib.parse.urlencode({
               'path':      path.rstrip('/') + '/',
               'fields':    ','.join(CATALOG_FIELDS),
               'filters':   json.dumps({'element_type': {'eq': 'FILE'},
                                        'creation_time': {'lt': int(created_before.timestamp() * 1000)}}),
               'page_size': 100000,
           }))
    while url:
        try:
            with opener.open(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
                body = json.loads(r.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Catalog query failed ({e.code}): {e.read()[:300]!r}") from None
        cols = body['prop_list']
        for rec in body['results']:
            yield dict(zip(cols, rec))
        url = body.get('next')


def load_rows(cfg, args, created_before):
    if args.catalog_file:
        with open(args.catalog_file) as fh:
            rows = json.load(fh)
        log.info("Loaded %d rows from %s", len(rows), args.catalog_file)
        return [r for r in rows if parse_catalog_time(r['creation_time']) < created_before]
    rows = list(catalog_query(cfg, cfg.get('catalog', 'catalog_root'), created_before))
    log.info("Catalog returned %d files created before %s", len(rows), created_before.isoformat())
    return rows


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

def next_run_after(now, tz, run_hour):
    """
    Local time of the next scheduled run: run_hour on the next calendar day.
    A nonexistent local time (spring-forward) resolves to the hour after,
    matching the timer's fallback run. Returned in UTC.
    """
    d = now.astimezone(tz).date() + timedelta(days=1)
    wall = datetime.combine(d, dtime(run_hour), tzinfo=tz)
    # zoneinfo maps a skipped wall time using the pre-transition offset,
    # i.e. 02:00 EST -> 03:00 EDT on the spring-forward day.
    return wall.astimezone(timezone.utc)


def classify(rows, now, next_run, max_age, catalog_root):
    """
    Split rows into today / tomorrow lists.

    today (= eligible): more than max_age since creation as of now
    tomorrow:           crosses max_age before the next run
    """
    root = catalog_root.rstrip('/') + '/'
    today, tomorrow = [], []
    for r in rows:
        path = r['parent_path'] + r['name']
        if not path.startswith(root):
            log.warning("Skipping row outside catalog_root: %r", path)
            continue
        created = parse_catalog_time(r['creation_time'])
        item = {
            'path':    path,
            'owner':   r.get('owner_name') or r.get('login_name') or uid_name(r.get('uid')),
            'size':    r.get('size') or 0,
            'created': created,
            'due':     created + max_age,
            'ctime':   parse_catalog_time(r['ctime']) if r.get('ctime') else None,
        }
        if item['due'] < now:
            today.append(item)
        elif item['due'] < next_run:
            tomorrow.append(item)
    key = lambda i: (i['due'], i['path'])
    return sorted(today, key=key), sorted(tomorrow, key=key)


# ---------------------------------------------------------------------------
# Deletion
# ---------------------------------------------------------------------------

def rel_parts(item_path, catalog_root):
    """Path components below catalog_root; None if any is empty, '.' or '..'."""
    parts = item_path[len(catalog_root.rstrip('/')) + 1:].split('/')
    return None if any(p in ('', '.', '..') for p in parts) else parts


def open_parent(root_fd, dirs):
    """
    Open each directory component under root_fd with O_NOFOLLOW and return an fd
    for the last one. A symlink anywhere in the path raises OSError (ELOOP /
    ENOTDIR), so root can never be steered outside local_root, even if a user
    swaps a directory for a symlink while we run.
    """
    fd = os.dup(root_fd)
    try:
        for d in dirs:
            nfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nfd
        return fd
    except BaseException:
        os.close(fd)
        raise


def delete_files(eligible, cfg, dry_run, deletion_log):
    catalog_root = cfg.get('catalog', 'catalog_root')
    local_root   = cfg.get('purge', 'local_root', fallback='').rstrip('/')
    cap          = cfg.getint('purge', 'max_delete_per_run', fallback=0)

    if not local_root:
        # Catalog-only report: scratch isn't mounted here, so nothing is checked on
        # disk and nothing can be deleted. Every eligible file is listed as would_delete.
        if not dry_run:
            raise RuntimeError("local_root is blank (Catalog-only report) but delete = true; "
                               "refusing to run")
        stats = defaultdict(int)
        for item in eligible:
            item['status'] = 'would_delete'
            stats['would_delete'] += 1
            stats['would_delete_bytes'] += item['size']
        log.info("Catalog-only report: %d file(s) not checked on disk", len(eligible))
        return stats, []

    if not os.path.isdir(local_root):
        raise RuntimeError(f"local_root {local_root} is not a directory (mount missing?)")
    if cap and len(eligible) > cap:
        raise RuntimeError(f"{len(eligible)} files eligible exceeds max_delete_per_run={cap}; "
                           "refusing to delete anything this run")

    stats = defaultdict(int)
    skipped = []
    root_fd = os.open(local_root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for item in eligible:
            parts = rel_parts(item['path'], catalog_root)
            if not parts:
                skipped.append((item, "bad path component"))
                item.update(status='skipped', reason="bad path component")
                continue
            local = os.path.join(local_root, *parts)
            try:
                pfd = open_parent(root_fd, parts[:-1])
            except FileNotFoundError:
                stats['gone'] += 1
                item['status'] = 'gone'
                continue
            except OSError as e:
                why = f"parent path not a plain directory (symlink?): {e}"
                skipped.append((item, why))
                item.update(status='skipped', reason=why)
                continue
            try:
                result = _delete_one(item, parts[-1], pfd, dry_run)
            finally:
                os.close(pfd)
            if result in ('gone', 'would_delete', 'deleted'):
                item['status'] = result
            else:
                item.update(status='skipped', reason=result)
            if result == 'gone':
                stats['gone'] += 1
            elif result == 'would_delete':
                stats['would_delete'] += 1
                stats['would_delete_bytes'] += item['size']
            elif result != 'deleted':
                skipped.append((item, result))
            else:
                stats['deleted'] += 1
                stats['deleted_bytes'] += item['size']
                deletion_log.write(f"{datetime.now(timezone.utc).isoformat()}\t{item['owner']}\t"
                                   f"{item['size']}\t{item['created'].isoformat()}\t{printable(local)}\n")
    finally:
        os.close(root_fd)

    for item, why in skipped:
        log.warning("SKIP %s: %s", printable(item['path']), why)
    return stats, skipped


def _delete_one(item, name, pfd, dry_run):
    """Check and unlink `name` in the already-opened parent dir. Returns a status or skip reason."""
    try:
        st = os.stat(name, dir_fd=pfd, follow_symlinks=False)
    except FileNotFoundError:
        return 'gone'
    except OSError as e:
        return f"stat failed: {e}"
    if not stat.S_ISREG(st.st_mode):
        return "not a regular file on disk"
    if item['ctime'] is None or abs(st.st_ctime - item['ctime'].timestamp()) > CTIME_TOLERANCE_S:
        return "changed since Catalog snapshot (ctime mismatch)"
    if dry_run:
        return 'would_delete'
    try:
        os.unlink(name, dir_fd=pfd)
    except FileNotFoundError:
        return 'gone'
    except OSError as e:
        return f"unlink failed: {e}"
    return 'deleted'


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def section(title, items, reasons=None):
    """One report section: totals per owner (and per skip reason). Files are only in the CSV."""
    total = sum(i['size'] for i in items)
    lines = [f"== {title}: {len(items):,} file(s), {fmt_bytes(total)} ==", ""]
    if items:
        lines.append(f"    {'owner':<14} {'files':>9}  {'size':>11}")
        for owner, (n, b) in owner_summary(items):
            lines.append(f"    {owner:<14} {n:>9,}  {fmt_bytes(b):>11}")
    if reasons:
        lines += ["", f"    {'files':>9}  reason"]
        for why, n in sorted(Counter(reasons).items(), key=lambda kv: -kv[1]):
            lines.append(f"    {n:>9,}  {printable(why)}")
    lines.append("")
    return lines


def owner_summary(items):
    by = defaultdict(lambda: [0, 0])
    for i in items:
        by[i['owner']][0] += 1
        by[i['owner']][1] += i['size']
    return sorted(by.items(), key=lambda kv: -kv[1][1])


def build_report(today, tomorrow, stats, skipped, now, next_run, tz, cfg, dry_run):
    max_days = cfg.getint('purge', 'max_age_days', fallback=30)
    verb = "WOULD BE DELETED (dry run / delete = false)" if dry_run else "DELETED"
    local_now, local_next = now.astimezone(tz), next_run.astimezone(tz)
    header = [
        f"TRACE scratch purge report - run {local_now:%a %Y-%m-%d %H:%M %Z}",
        f"Rule: files are deleted once more than {max_days} days have passed since creation",
        "      (VAST Catalog creation_time). Runs daily; next run "
        f"{local_next:%a %Y-%m-%d %H:%M %Z}.",
        f"Path: {cfg.get('catalog', 'catalog_root')}    Times: {tz.key}",
        "",
    ]
    if not cfg.get('purge', 'local_root', fallback='').strip():
        header.insert(4, "Catalog-only report: scratch is not mounted on this host, so files were "
                         "not checked on disk and nothing was deleted.")
    skipped_items = [i for i, _ in skipped]
    skipped_ids = {id(i) for i in skipped_items}
    done = [i for i in today if id(i) not in skipped_ids]
    text = "\n".join(
        header
        + section(f"{verb} TODAY ({local_now:%a %Y-%m-%d})", done)
        + section("SKIPPED TODAY - changed since Catalog snapshot or unsafe path; retried next run",
                  skipped_items, [why for _, why in skipped])
        + section(f"TO BE DELETED TOMORROW (next run {local_next:%a %Y-%m-%d %H:%M})", tomorrow)
        + ["Every file is listed in the deletion_list CSV (dashboard: /admin/scratch-files)."])

    if dry_run:
        result = (f"{stats.get('would_delete', 0):,} file(s), "
                  f"{fmt_bytes(stats.get('would_delete_bytes', 0))} would be deleted")
    else:
        result = (f"{stats.get('deleted', 0):,} file(s), {fmt_bytes(stats.get('deleted_bytes', 0))} deleted")
    body = header[:4] + [
        "",
        f"Today ({local_now:%a %b %d}): {result}; "
        f"{len(skipped):,} skipped; {stats.get('gone', 0):,} already gone.",
    ]
    for owner, (n, b) in owner_summary(done)[:20]:
        body.append(f"    {owner:<14} {n:>9,} files  {fmt_bytes(b):>11}")
    body += ["", f"Tomorrow ({local_next:%a %b %d}): {len(tomorrow):,} file(s), "
                 f"{fmt_bytes(sum(i['size'] for i in tomorrow))} will be deleted."]
    for owner, (n, b) in owner_summary(tomorrow)[:20]:
        body.append(f"    {owner:<14} {n:>9,} files  {fmt_bytes(b):>11}")
    body += ["", "Attached: the report, and the full file list as gzipped CSV (if small enough "
                 "to email; otherwise download it from the dashboard, /admin/scratch-files)."]
    return text, "\n".join(body)


def send_mail(cfg, recipients, subject, body, attachments=()):
    """
    attachments = [(path, filename)]. Files are attached in order until the total
    would pass [report] attach_max_mb; the rest are named in the body instead.
    """
    msg = EmailMessage()
    msg['From'] = cfg.get('report', 'from_address')
    msg['To'] = ', '.join(recipients)
    msg['Subject'] = subject
    budget = cfg.getint('report', 'attach_max_mb', fallback=20) * 1_000_000
    parts, left_out = [], []
    for path, fname in attachments:
        size = os.path.getsize(path)
        if size > budget:
            left_out.append(f"{fname} ({fmt_bytes(size)})")
            continue
        budget -= size
        mtype = ('application', 'gzip') if fname.endswith('.gz') else ('text', 'plain')
        with open(path, 'rb') as fh:
            parts.append((fh.read(), fname, mtype))
    if left_out:
        body += (f"\n\nToo large to email: {', '.join(left_out)}. Saved on "
                 f"{os.uname().nodename} under {cfg.get('purge', 'state_dir')}/reports/.")
    msg.set_content(body)
    for data, fname, mtype in parts:
        msg.add_attachment(data, maintype=mtype[0], subtype=mtype[1], filename=fname)

    with smtplib.SMTP(cfg.get('report', 'smtp_host'), cfg.getint('report', 'smtp_port', fallback=587),
                      timeout=60) as smtp:
        smtp.ehlo()
        if cfg.getboolean('report', 'smtp_starttls', fallback=True):
            smtp.starttls()
            smtp.ehlo()
        user = cfg.get('report', 'smtp_user', fallback='')
        if user:
            smtp.login(user, os.environ.get('SMTP_PASSWORD', ''))
        smtp.send_message(msg)
    log.info("Emailed '%s' to %s", subject, ', '.join(recipients))


# ---------------------------------------------------------------------------
# File list (CSV) and upload to the dashboard
# ---------------------------------------------------------------------------

CSV_FIELDS = ['status', 'path', 'owner', 'size_bytes', 'created', 'eligible_after', 'reason']


def write_file_list(path, today, tomorrow, tz):
    """
    Write every file this run handled plus tomorrow's files as gzipped CSV.
    status: deleted | would_delete | skipped | gone | tomorrow. Returns a summary dict.
    """
    summary = defaultdict(lambda: {'files': 0, 'bytes': 0})
    tmp = path + '.tmp'
    with gzip.open(tmp, 'wt', encoding='utf-8', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(CSV_FIELDS)
        for items, default in ((today, None), (tomorrow, 'tomorrow')):
            for i in items:
                status = default or i.get('status', 'skipped')
                summary[status]['files'] += 1
                summary[status]['bytes'] += i['size']
                w.writerow([status, printable(i['path']), i['owner'], i['size'],
                            i['created'].astimezone(tz).isoformat(timespec='seconds'),
                            i['due'].astimezone(tz).isoformat(timespec='seconds'),
                            i.get('reason', '')])
    os.replace(tmp, path)
    return dict(summary)


RUNNING_MARKER = 'running.json'   # on the dashboard while a run is in progress


def _sftp_batch(cfg, batch):
    """Run sftp batch commands against [upload] user@host. Raises on failure."""
    host, user = cfg.get('upload', 'host'), cfg.get('upload', 'user')
    cmd = ['sftp', '-b', '-', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
           '-o', f"ConnectTimeout={cfg.getint('upload', 'connect_timeout', fallback=30)}"]
    if cfg.get('upload', 'ssh_key', fallback=''):
        cmd += ['-i', cfg.get('upload', 'ssh_key'), '-o', 'IdentitiesOnly=yes']
    if cfg.get('upload', 'known_hosts', fallback=''):
        cmd += ['-o', f"UserKnownHostsFile={cfg.get('upload', 'known_hosts')}"]
    cmd.append(f"{user}@{host}")
    r = subprocess.run(cmd, input='\n'.join(batch) + '\n', capture_output=True, text=True,
                       timeout=cfg.getint('upload', 'timeout', fallback=600))
    if r.returncode != 0:
        raise RuntimeError(f"sftp to {user}@{host} failed (rc={r.returncode}): "
                           f"{(r.stderr or r.stdout).strip()[-500:]}")


def _remote_dir(cfg):
    return cfg.get('upload', 'remote_dir', fallback='.').rstrip('/') or '/'


def upload_reports(cfg, files, remove=()):
    """
    sftp `files` to [upload] user@host:remote_dir, then delete the `remove`
    names there. Each file is written as <name>.part and renamed, so the
    dashboard never lists a half-written file. Raises on failure.
    """
    remote_dir = _remote_dir(cfg)
    batch = []
    for f in files:
        name = os.path.basename(f)
        if any(c in name for c in '"\\\n') or any(c in f for c in '"\n'):
            raise ValueError(f"unsafe file name for sftp batch: {f!r}")
        dest = f"{remote_dir}/{name}"
        batch += [f'put "{f}" "{dest}.part"', f'-rm "{dest}"', f'rename "{dest}.part" "{dest}"']
    batch += [f'-rm "{remote_dir}/{name}"' for name in remove]
    _sftp_batch(cfg, batch)
    log.info("Uploaded %s to %s@%s:%s", ', '.join(os.path.basename(f) for f in files) or '(nothing)',
             cfg.get('upload', 'user'), cfg.get('upload', 'host'), remote_dir)


def upload_running_marker(cfg, state_dir, started, dry_run):
    """Put running.json on the dashboard so it can show that a run is in progress."""
    path = os.path.join(state_dir, RUNNING_MARKER)
    with open(path, 'w') as fh:
        json.dump({'host': os.uname().nodename, 'pid': os.getpid(), 'started_at': started.isoformat(),
                   'catalog_root': cfg.get('catalog', 'catalog_root'), 'dry_run': dry_run}, fh)
    upload_reports(cfg, [path])


def clear_running_marker(cfg):
    _sftp_batch(cfg, [f'-rm "{_remote_dir(cfg)}/{RUNNING_MARKER}"'])
    log.info("Cleared %s on %s", RUNNING_MARKER, cfg.get('upload', 'host'))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def run(args, cfg):
    tz       = ZoneInfo(cfg.get('report', 'timezone', fallback='America/New_York'))
    max_age  = timedelta(days=cfg.getint('purge', 'max_age_days', fallback=30))
    run_hour = cfg.getint('purge', 'run_hour', fallback=2)
    if args.now:
        now = datetime.fromisoformat(args.now)
        now = (now if now.tzinfo else now.replace(tzinfo=tz)).astimezone(timezone.utc)
    else:
        now = datetime.now(timezone.utc)
    local_now = now.astimezone(tz)
    next_run  = next_run_after(now, tz, run_hour)
    manual    = bool(args.dry_run or args.now or args.force)

    state_dir = cfg.get('purge', 'state_dir')
    os.makedirs(os.path.join(state_dir, 'reports'), exist_ok=True)
    state_path = os.path.join(state_dir, 'state.json')
    state = {}
    if os.path.exists(state_path):
        with open(state_path) as fh:
            state = json.load(fh)

    # The timer fires at run_hour and run_hour+1 (DST fallback); only one run per day does work.
    if not manual and not args.dump_catalog and state.get('last_run_date') == local_now.date().isoformat():
        log.info("Already ran today (%s); nothing to do", state['last_run_date'])
        return 0

    dry_run = args.dry_run or not cfg.getboolean('purge', 'delete', fallback=False)
    # Runs that upload their reports also flag themselves as running on the dashboard.
    uploading = (cfg.getboolean('upload', 'enabled', fallback=False) and (not manual or args.upload)
                 and not args.now and not args.dump_catalog)
    marker = {'up': False}
    if uploading:
        try:
            upload_running_marker(cfg, state_dir, now, dry_run)
            marker['up'] = True
        except Exception:
            log.warning("could not upload the running marker; continuing", exc_info=True)
    try:
        return _run_purge(args, cfg, tz, max_age, now, local_now, next_run, manual, dry_run,
                          state_dir, state_path, state, uploading, marker)
    finally:
        if marker['up']:
            try:
                clear_running_marker(cfg)
            except Exception:
                log.warning("could not clear the running marker on the dashboard", exc_info=True)


def _run_purge(args, cfg, tz, max_age, now, local_now, next_run, manual, dry_run,
               state_dir, state_path, state, uploading, marker):
    rows = load_rows(cfg, args, next_run - max_age)
    if args.dump_catalog:
        with open(args.dump_catalog, 'w') as fh:
            json.dump(rows, fh)
        log.info("Wrote %d rows to %s", len(rows), args.dump_catalog)
        return 0

    today, tomorrow = classify(rows, now, next_run, max_age, cfg.get('catalog', 'catalog_root'))
    log.info("now=%s next_run=%s today=%d tomorrow=%d", local_now.isoformat(),
             next_run.astimezone(tz).isoformat(), len(today), len(tomorrow))

    with open(os.path.join(state_dir, 'deleted.tsv'), 'a') as dl:
        stats, skipped = delete_files(today, cfg, dry_run, dl)
    log.info("deletion%s: %s, skipped=%d", " (dry run)" if dry_run else "", dict(stats), len(skipped))

    text, body = build_report(today, tomorrow, stats, skipped, now, next_run, tz, cfg, dry_run)
    if args.report_out:
        with open(args.report_out, 'w') as fh:
            fh.write(text)
    saved = []
    if not args.now:
        reports = os.path.join(state_dir, 'reports')
        day = f"{local_now:%Y-%m-%d}"
        report_path = os.path.join(reports, f"report_{day}.txt")
        with open(report_path, 'w') as fh:
            fh.write(text)
        csv_path = os.path.join(reports, f"deletion_list_{day}.csv.gz")
        summary = write_file_list(csv_path, today, tomorrow, tz)
        json_path = os.path.join(reports, f"deletion_list_{day}.json")
        with open(json_path + '.tmp', 'w') as fh:
            json.dump({'date': day, 'run_at': now.isoformat(), 'host': os.uname().nodename,
                       'catalog_root': cfg.get('catalog', 'catalog_root'), 'dry_run': dry_run,
                       'catalog_only': not cfg.get('purge', 'local_root', fallback='').strip(),
                       'max_age_days': max_age.days, 'next_run': next_run.isoformat(),
                       'duration_s': round((datetime.now(timezone.utc) - now).total_seconds()),
                       'summary': summary}, fh, indent=1)
        os.replace(json_path + '.tmp', json_path)
        saved = [csv_path, report_path, json_path]   # json last: the dashboard lists by it
    # Manual runs (--dry-run / --now / --force) only email with --force-report.
    # A mail failure is reported via the exit code but must not undo the run
    # bookkeeping below (files are already deleted).
    rc = 0
    if email_enabled(cfg, args) and (not manual or args.force_report):
        try:
            send_mail(cfg, recipients(cfg, args),
                      f"[scratch purge] {cfg.get('catalog', 'catalog_root')} {local_now:%Y-%m-%d}",
                      body, [(saved[1], f"scratch_purge_{local_now:%Y-%m-%d}.txt"),
                             (saved[0], f"scratch_purge_{local_now:%Y-%m-%d}.csv.gz")]
                      if saved else [])
        except Exception:
            log.exception("could not email the report (saved under %s/reports/)", state_dir)
            rc = 1

    # Manual runs (--dry-run / --now / --force) only upload with --upload.
    if saved and uploading:
        try:
            upload_reports(cfg, saved, remove=[RUNNING_MARKER] if marker['up'] else [])
            marker['up'] = False
        except Exception:
            log.exception("could not upload the reports (saved under %s/reports/)", state_dir)
            rc = 1

    if not manual:
        state.update(last_run_date=local_now.date().isoformat(), last_run_at=now.isoformat())
        tmp = state_path + '.tmp'
        with open(tmp, 'w') as fh:
            json.dump(state, fh)
        os.replace(tmp, state_path)
    return rc


def email_enabled(cfg, args):
    """[report] email = false (or --no-email) turns all mail off; reports are still saved."""
    return not args.no_email and cfg.getboolean('report', 'email', fallback=True)


def recipients(cfg, args):
    return args.to or [a.strip() for a in cfg.get('report', 'recipients').split(',') if a.strip()]


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    p.add_argument('--config', default='/etc/scratch-purge/scratch-purge.ini')
    p.add_argument('--now', help='Pretend the current time is this ISO timestamp (testing)')
    p.add_argument('--dry-run', action='store_true', help='Do not delete anything')
    p.add_argument('--force', action='store_true', help='Run even if today\'s run already happened')
    p.add_argument('--force-report', action='store_true', help='Email the report on a manual run')
    p.add_argument('--no-email', action='store_true', help='Do not email anything')
    p.add_argument('--to', action='append', help='Override report recipients (repeatable)')
    p.add_argument('--catalog-file', help='Read Catalog rows from this JSON file instead of the API')
    p.add_argument('--dump-catalog', metavar='FILE', help='Write Catalog rows to FILE and exit')
    p.add_argument('--report-out', metavar='FILE', help='Also write the report text here')
    p.add_argument('--upload', action='store_true', help='Upload reports on a manual run')
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    cfg = configparser.ConfigParser()
    if not cfg.read(args.config):
        sys.exit(f"Cannot read config {args.config}")
    try:
        return run(args, cfg)
    except Exception as e:
        log.exception("scratch purge failed")
        if email_enabled(cfg, args) and not (args.dry_run or args.now):
            try:
                send_mail(cfg, recipients(cfg, args),
                          f"[scratch purge] FAILED on {os.uname().nodename}",
                          f"The scratch purge run failed; nothing more was deleted this run.\n\n"
                          f"{type(e).__name__}: {e}\n\nSee: journalctl -u scratch-purge")
            except Exception:
                log.exception("could not send failure email")
        return 1


if __name__ == '__main__':
    sys.exit(main())
