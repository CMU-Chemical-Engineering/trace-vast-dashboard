#!/usr/bin/env python3
"""
Build the scratch age summary shown at /admin/scratch-files and save it to disk.

Per-owner totals of /trace/scratch split at [scratch_summary] days (default 30)
by VAST Catalog creation time: ">= N days" and "< N days". Run every 12 hours by
scratch-summary.timer (deploy/scratch-summary/); the web page only reads the
file, so it loads instantly and never starts a Catalog query itself.

Output: [scratch_summary] file (default /var/lib/vast-quota-web/scratch_summary.json),
written atomically:
    {"days": 30, "built_at": <epoch>, "duration_s": ..., "rows": [...],
     "last_attempt_at": <epoch>, "last_error": null}
A failed build keeps the previous rows and records last_error / last_attempt_at.

Usage (from /opt/vast-quota-web, as apache):
    python3 scripts/build_scratch_summary.py
"""
import json
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                           # noqa: E402
from modules.vast_client import get_scratch_age_summary  # noqa: E402

DEFAULT_FILE = '/var/lib/vast-quota-web/scratch_summary.json'
log = logging.getLogger('build_scratch_summary')


def summary_settings():
    return (config.getint('scratch_summary', 'days', 30),
            config.get('scratch_summary', 'file', DEFAULT_FILE))


def write_json(path, data):
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, 'w') as fh:
        json.dump(data, fh)
    os.chmod(tmp, 0o640)    # apache only (the web app runs as apache)
    os.replace(tmp, path)


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    days, path = summary_settings()
    try:
        with open(path) as fh:
            prev = json.load(fh)
    except (OSError, ValueError):
        prev = {}

    started = time.time()
    try:
        rows = get_scratch_age_summary(days)
    except Exception as e:
        log.exception("scratch summary build failed")
        prev.update(last_attempt_at=started, last_error=f"{type(e).__name__}: {e}")
        write_json(path, prev)
        return 1

    done = time.time()
    write_json(path, {'days': days, 'built_at': done, 'duration_s': round(done - started, 1),
                      'rows': rows, 'last_attempt_at': started, 'last_error': None})
    log.info("Wrote %d owners (%dd split) to %s in %.0fs", len(rows), days, path, done - started)
    return 0


if __name__ == '__main__':
    sys.exit(main())
