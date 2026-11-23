#!/usr/bin/env python3
"""
Pull every VAST quota and save them to disk.

The web pages read this file (modules/quota_store.py) instead of calling VAST on each
page load, which took 4-7 s per page. Run every 10 minutes by quota-cache.timer
(deploy/quota-cache/). Per-directory sizes come from scripts/build_dir_sizes.py.

Output: [quota_cache] file (default /var/lib/vast-quota-web/quotas.json), written atomically:
    {"built_at": <epoch>, "duration_s": ..., "quotas": [<VAST quota dict>],
     "last_attempt_at": <epoch>, "last_error": null}
A failed pull keeps the previous quotas and records last_error / last_attempt_at.

Usage (from /opt/vast-quota-web, as apache):
    python3 scripts/collect_quotas.py
"""
import json
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                                         # noqa: E402
from modules.vast_client import get_vast_client  # noqa: E402

DEFAULT_FILE = '/var/lib/vast-quota-web/quotas.json'
log = logging.getLogger('collect_quotas')


def cache_file():
    return config.get('quota_cache', 'file', DEFAULT_FILE)


def write_json(path, data):
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, 'w') as fh:
        json.dump(data, fh, default=str)
    os.chmod(tmp, 0o640)    # apache only (the web app runs as apache)
    os.replace(tmp, path)


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    path = cache_file()
    try:
        with open(path) as fh:
            prev = json.load(fh)
    except (OSError, ValueError):
        prev = {}

    started = time.time()
    try:
        quotas = list(get_vast_client().quotas.get())
    except Exception as e:
        log.exception("quota pull failed")
        prev.update(last_attempt_at=started, last_error=f"{type(e).__name__}: {e}")
        write_json(path, prev)
        return 1

    done = time.time()
    write_json(path, {'built_at': done, 'duration_s': round(done - started, 1), 'quotas': quotas,
                      'last_attempt_at': started, 'last_error': None})
    log.info("Wrote %d quotas to %s in %.0fs", len(quotas), path, done - started)
    return 0


if __name__ == '__main__':
    sys.exit(main())
