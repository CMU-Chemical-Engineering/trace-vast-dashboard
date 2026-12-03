"""
Quota data for the web pages, read from the file scripts/collect_quotas.py writes every
10 minutes, so page loads never wait on VAST. Same functions as modules/vast_client.py.

If the file doesn't exist yet (collector never ran), each function falls back to the
live VAST call so the site still works, just slowly.
"""
import copy
import json
import logging
import os
import threading

import config
from modules import vast_client
from modules.grouper_client import get_grouper_group

DEFAULT_FILE = '/var/lib/vast-quota-web/quotas.json'
DIR_SIZES_FILE = '/var/lib/vast-quota-web/dir_sizes.json'     # scripts/build_dir_sizes.py, twice a day
logger = logging.getLogger(__name__)
_lock = threading.Lock()
_caches = {}                # path -> {'mtime', 'data'}


def _load(path):
    """Parsed JSON file, re-read only when it changes; None if it doesn't exist."""
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    with _lock:
        c = _caches.setdefault(path, {'mtime': None, 'data': None})
        if mtime != c['mtime']:
            try:
                with open(path, encoding='utf-8') as fh:
                    data = json.load(fh)
            except (OSError, ValueError) as e:
                logger.error(f"Unreadable cache file {path}: {e}")
                return c['data']
            c.update(mtime=mtime, data=data)
        return c['data']


def snapshot():
    """The saved quota collector output (dict), or None if there is none."""
    return _load(config.get('quota_cache', 'file', DEFAULT_FILE))


def _with_dirs(q):
    """Copy of quota `q` with 'dir_sizes' (exact per-directory sizes from the Catalog) if built."""
    q = _copy(q)
    if q:
        d = _load(config.get('dir_sizes', 'file', DIR_SIZES_FILE)) or {}
        q['dir_sizes'] = (d.get('paths') or {}).get((q.get('path') or '').rstrip('/'))
    return q


def snapshot_info():
    """{'built_at', 'last_error', 'last_attempt_at'} for the "data as of" line, or None."""
    s = snapshot()
    if not s or not s.get('built_at'):
        return None
    return {k: s.get(k) for k in ('built_at', 'last_error', 'last_attempt_at')}


def _quotas():
    s = snapshot()
    return s.get('quotas') if s and s.get('quotas') is not None else None


def _copy(q):
    # Callers may add keys; never let that leak into the shared cache
    return copy.deepcopy(q) if q else None


def get_all_quotas():
    quotas = _quotas()
    if quotas is None:
        return vast_client.get_all_quotas()
    return sorted((vast_client.summarize_quota(q) for q in quotas), key=lambda x: x['path'] or '')


def get_quota_by_id(quota_id):
    quotas = _quotas()
    if quotas is None:
        return vast_client.get_quota_by_id(quota_id)
    return _with_dirs(next((q for q in quotas if q.get('id') == quota_id), None))


def get_scratch_quota():
    quotas = _quotas()
    if quotas is None:
        return vast_client.get_scratch_quota()
    path = config.get('vast', 'scratch_path', '/trace/scratch')
    return _with_dirs(next((q for q in quotas if q.get('path') == path), None))


def get_quota_for_user(andrew_id):
    """The user's trace group from Grouper (live), matched to a quota the same way
    vast_client.find_quota_by_group does: first quota whose name contains the group name."""
    quotas = _quotas()
    if quotas is None:
        return vast_client.get_quota_for_user(andrew_id)
    group = get_grouper_group(andrew_id)
    if not group:
        return None
    g = group.lower()
    return _with_dirs(next((q for q in quotas if g in (q.get('name') or '').lower()), None))
