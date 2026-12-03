#!/usr/bin/env python3
"""
Build exact per-directory sizes for every VAST quota from the VAST Catalog and save them.

"Usage by Directory" on the quota pages reads this file (modules/quota_store.py). It
replaces the VMS Capacity API, whose per-directory numbers are an estimate: on small
directories they varied by 10-25% between refreshes while nothing changed, and some
small folders were stale (metis showed 4.86 GB against 2.30 GB of files). Catalog sums
match the quota usage exactly, but lag by up to ~1 hour (Catalog snapshot age).

About 80M files in total; the largest quota (17M files) takes ~3 minutes and ~1.7 GB of
memory, so quotas are scanned two at a time. Run twice a day (08:45, 20:45) by dir-sizes.timer
(deploy/dir-sizes/).

Output: [dir_sizes] file (default /var/lib/vast-quota-web/dir_sizes.json), written atomically:
    {"built_at": <epoch>, "duration_s": ..., "paths": {"<quota path>": {
        "total_bytes", "total_files", "subdirectories": [{"path", "bytes", "files"}],
        "built_at"}}, "last_attempt_at": <epoch>, "last_error": null}
A path that fails keeps its previous entry; last_error lists the failures.

Usage (from /opt/vast-quota-web, as apache):
    python3 scripts/build_dir_sizes.py
"""
import json
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                                         # noqa: E402
from modules.vast_client import get_vast_client, get_directory_sizes  # noqa: E402

DEFAULT_FILE = '/var/lib/vast-quota-web/dir_sizes.json'
log = logging.getLogger('build_dir_sizes')


def write_json(path, data):
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, 'w') as fh:
        json.dump(data, fh)
    os.chmod(tmp, 0o640)    # apache only (the web app runs as apache)
    os.replace(tmp, path)


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    path = config.get('dir_sizes', 'file', DEFAULT_FILE)
    workers = config.getint('dir_sizes', 'workers', 2)
    try:
        with open(path) as fh:
            prev = json.load(fh)
    except (OSError, ValueError):
        prev = {}
    paths = dict(prev.get('paths') or {})

    started = time.time()
    try:
        quota_paths = sorted({(q.get('path') or '').rstrip('/') for q in get_vast_client().quotas.get()} - {''})
    except Exception as e:
        log.exception("quota list failed")
        prev.update(last_attempt_at=started, last_error=f"{type(e).__name__}: {e}")
        write_json(path, prev)
        return 1

    def one(p):
        t = time.time()
        try:
            d = get_directory_sizes(p)
        except Exception as e:
            log.warning("%s failed: %s", p, e)
            return p, None, f"{p}: {type(e).__name__}: {e}"
        d['built_at'] = time.time()
        log.info("%s: %d files, %.1f GB in %.0fs", p, d['total_files'], d['total_bytes'] / 1e9, time.time() - t)
        return p, d, None

    errors = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for p, d, err in ex.map(one, quota_paths):
            if d:
                paths[p] = d
            else:
                errors.append(err)
    for gone in set(paths) - set(quota_paths):      # quota removed
        del paths[gone]

    done = time.time()
    write_json(path, {'built_at': done, 'duration_s': round(done - started, 1), 'paths': paths,
                      'last_attempt_at': started, 'last_error': '; '.join(errors) or None})
    log.info("Wrote %d quota paths to %s in %.0fs (%d failed)", len(paths), path, done - started, len(errors))
    return 1 if errors else 0


if __name__ == '__main__':
    sys.exit(main())
