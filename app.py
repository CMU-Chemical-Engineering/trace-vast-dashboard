"""VAST Quota Dashboard - Minimal Flask Application"""
import sys
sys.path.insert(0, '/opt/vast-quota-web')

from flask import Flask, render_template, request, redirect, url_for, abort
from modules.auth import get_current_user, login_required
from modules.grouper_client import user_in_grouper_group, GrouperUnavailable
# Pages read quota data from the collector's file (scripts/collect_quotas.py), not VAST directly
from modules.quota_store import (get_quota_for_user, get_scratch_quota, get_all_quotas,
                                 get_quota_by_id, snapshot_info)
from modules.formatting import format_bytes, calculate_percentage
import config
import json
import logging
import re
import time

app = Flask(__name__)
app.config['SECRET_KEY'] = 'dev-secret-key-change-in-production'

# Set debug mode from config (works for both WSGI and standalone)
import sys
import os
print(f"[STARTUP] CWD: {os.getcwd()}", file=sys.stderr, flush=True)
print(f"[STARTUP] Config file: {config.config_file if hasattr(config, 'config_file') else 'None'}", file=sys.stderr, flush=True)
print(f"[STARTUP] Flask section: {config.config.has_section('flask')}", file=sys.stderr, flush=True)
print(f"[STARTUP] Debug raw value: '{config.config.get('flask', 'debug', fallback='NOTFOUND')}'", file=sys.stderr, flush=True)
app.debug = config.getboolean('flask', 'debug', False)
print(f"[STARTUP] DEBUG MODE: {app.debug}", file=sys.stderr, flush=True)

# Configure logging
# Production (debug=false): stderr only — systemd captures it into journalctl
# Debug (debug=true): stderr + optional file from config [logging] file =
_debug = config.getboolean('flask', 'debug', False)
log_level = logging.DEBUG if _debug else logging.INFO
log_format = '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
handlers = [logging.StreamHandler()]

if _debug:
    import os
    log_file = os.path.join(os.getcwd(), 'logs', 'app.log')
    os.makedirs(os.path.dirname(log_file), exist_ok=True)
    handlers.append(logging.FileHandler(log_file))

logging.basicConfig(level=log_level, format=log_format, handlers=handlers)
logger = logging.getLogger(__name__)


@app.template_filter('localtime')
def _localtime_filter(ts):
    from datetime import datetime
    return datetime.fromtimestamp(ts).astimezone().strftime('%a %b %d %H:%M %Z')


@app.template_filter('isotime')
def _isotime_filter(value):
    """ISO-8601 string (any offset) -> local time like the localtime filter; bad values pass through."""
    from datetime import datetime
    try:
        return datetime.fromisoformat(value).astimezone().strftime('%a %b %d %Y %H:%M %Z')
    except (TypeError, ValueError):
        return value


@app.template_filter('duration')
def duration_filter(seconds):
    """3725 -> '1h 2m', 250 -> '4m 10s', 42 -> '42s'."""
    try:
        s = int(seconds)
    except (TypeError, ValueError):
        return '—'
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m}m" if h else f"{m}m {s}s" if m else f"{s}s"


@app.template_filter('filesize')
def _filesize_filter(n):
    return format_bytes(n) if n else '0 B'


_NAV_ADMIN_CACHE = {}       # user -> (checked_at, is_admin); only decides which nav links show
_NAV_ADMIN_TTL = 300


def _admin_status(user):
    """True/False from Grouper, or None if Grouper could not be asked (already logged by grouper_client)."""
    if not user:
        return False
    group = config.get('grouper', 'admin_group', '')
    if not group:
        return False
    try:
        return user_in_grouper_group(user, group)
    except GrouperUnavailable:
        return None


def _check_admin_access(user):
    """True only if Grouper confirms admin membership. Grouper down = no admin access (fail closed)."""
    return _admin_status(user) is True


def _nav_is_admin(user):
    """Cached admin check for the navbar only (it runs on every page); never used to grant access."""
    hit = _NAV_ADMIN_CACHE.get(user)
    if hit and time.time() - hit[0] < _NAV_ADMIN_TTL:
        return hit[1]
    status = _admin_status(user)
    if status is None:
        return False  # Grouper down: hide the menu, and don't cache the failure
    _NAV_ADMIN_CACHE[user] = (time.time(), status)
    return status


@app.context_processor
def _nav_context():
    """Navbar state for base.html: who is logged in and whether to show the Admin menu."""
    user = get_current_user()
    try:
        admin = app.debug or _nav_is_admin(user)
    except Exception as e:                      # never break a page over the menu
        logger.warning(f"Admin check failed for {user}: {e}")
        admin = False
    return {'nav_user': user, 'nav_admin': admin, 'nav_endpoint': request.endpoint,
            'quota_data': snapshot_info(), 'now_ts': time.time()}


def _format_quota_for_display(quota):
    """Format a raw VAST quota dict into the shape expected by dashboard.html."""
    hard_limit = quota.get('hard_limit')
    soft_limit = quota.get('soft_limit')
    used_effective = quota.get('used_effective_capacity') or quota.get('used_effective')

    used_inodes = quota.get('used_inodes')
    soft_limit_inodes = quota.get('soft_limit_inodes')
    hard_limit_inodes = quota.get('hard_limit_inodes')

    api_pct = quota.get('percent_capacity')
    if api_pct is not None:
        usage_pct = api_pct
    elif hard_limit and used_effective:
        usage_pct = calculate_percentage(used_effective, hard_limit)
    else:
        usage_pct = 0

    inode_usage_pct = 0
    if hard_limit_inodes and used_inodes:
        inode_usage_pct = calculate_percentage(used_inodes, hard_limit_inodes)
    elif soft_limit_inodes and used_inodes:
        inode_usage_pct = calculate_percentage(used_inodes, soft_limit_inodes)

    return {
        'name': quota.get('name'),
        'path': quota.get('path'),
        'guid': quota.get('guid'),
        'state': quota.get('state'),
        'cluster': quota.get('cluster'),
        'tenant_name': quota.get('tenant_name'),
        'hard_limit': format_bytes(hard_limit),
        'soft_limit': format_bytes(soft_limit),
        'used_effective': format_bytes(used_effective),
        'hard_limit_bytes': hard_limit,
        'soft_limit_bytes': soft_limit,
        'used_effective_bytes': used_effective,
        'used_inodes': f"{used_inodes:,}" if used_inodes else 'N/A',
        'soft_limit_inodes': f"{soft_limit_inodes:,}" if soft_limit_inodes else 'No limit',
        'hard_limit_inodes': f"{hard_limit_inodes:,}" if hard_limit_inodes else 'No limit',
        'inode_usage_percentage': f"{inode_usage_pct:.1f}" if inode_usage_pct > 0 else None,
        'usage_percentage': f"{usage_pct:.1f}",
        # Same figure VAST enforces and the percentage uses (used_effective), not the Capacity API estimate
        'remaining': format_bytes(max(hard_limit - used_effective, 0)) if hard_limit and used_effective is not None else None,
        'grace_period': quota.get('grace_period'),
        # Exact per-directory sizes from the VAST Catalog (scripts/build_dir_sizes.py), or None
        'dir_sizes': quota.get('dir_sizes'),
    }


def _quota_label(q):
    """Short name for a quota: VAST names are often just 'Quota for <path>'."""
    name = q.get('name') or ''
    if name.startswith('Quota for '):
        name = name[len('Quota for '):]
    if name and name == q.get('path'):
        name = name.rstrip('/').split('/')[-1]
    return name or q.get('path') or 'Quota'


app.jinja_env.globals['quota_label'] = _quota_label
app.jinja_env.tests['startswith'] = lambda value, prefix: str(value).startswith(prefix)
app.jinja_env.tests['contains'] = lambda value, part: part in str(value)


@app.route('/')
def landing():
    """Public landing page - no authentication required."""
    return render_template('landing.html')

@app.route('/dashboard')
def dashboard():
    """Authenticated dashboard - requires Shibboleth authentication via Apache."""
    current_user = get_current_user()

    # In production mode (debug=false), Apache/Shibboleth handles authentication
    # If we reach here without current_user in production, something is wrong
    if not app.debug and not current_user:
        logger.error("No REMOTE_USER set after Shibboleth authentication")
        abort(403, "Authentication failed - REMOTE_USER not set")

    search_user = request.args.get('user', '').strip()

    # In production mode, ignore search_user (only allow in debug mode)
    if not app.debug and search_user:
        logger.warning(f"User {current_user} attempted to search for another user in production mode")
        search_user = ''

    # Debug mode with no login: ask whose quota to show. Otherwise show your own.
    if not search_user and app.debug and not current_user:
        return render_template('search_prompt.html')

    # Determine which user's quota to fetch
    if search_user:
        # Only reachable in debug mode
        user = search_user
        logger.info(f"User {current_user} searching for quota of: {user}")
    else:
        user = current_user
        logger.info(f"Fetching quota for user: {user}")

    # Get quota for user
    try:
        quota = get_quota_for_user(user)
    except GrouperUnavailable:
        # Details are in the log (grouper_client); users get a generic message only
        logger.warning("Dashboard for %s unavailable: Grouper lookup failed", user)
        return render_template('error.html',
                             error_message="The group membership service is temporarily unavailable. "
                                           "Please try again in a few minutes.",
                             show_back_button=False)

    if app.debug and quota:
        import json
        logger.debug(f"Raw VAST quota response for '{user}':\n{json.dumps(quota, indent=2, default=str)}")

    if not quota:
        error_msg = f"No quota found for user '{user}'."
        if search_user:
            error_msg += " The user may not exist or may not have any Unix groups assigned."
        return render_template('error.html',
                             error_message=error_msg,
                             show_back_button=bool(search_user))
    
    quota_display = _format_quota_for_display(quota)

    return render_template('dashboard.html',
                         current_user=current_user,
                         displayed_user=user,
                         is_search=(search_user != ''),
                         debug_mode=app.debug,
                         quota=quota_display)

@app.route('/scratch')
def scratch():
    """Scratch quota page — restricted to members of the configured Grouper group."""
    current_user = get_current_user()

    if not app.debug and not current_user:
        logger.error("No REMOTE_USER set after Shibboleth authentication")
        abort(403, "Authentication failed - REMOTE_USER not set")

    # In production, enforce Grouper group membership
    if not app.debug:
        if not _check_admin_access(current_user):
            logger.warning(f"User '{current_user}' attempted to access /scratch without group membership")
            abort(403, "You do not have permission to view the scratch quota.")

    quota = get_scratch_quota()

    if not quota:
        scratch_path = config.get('vast', 'scratch_path', '/trace/scratch')
        return render_template('error.html',
                               error_message=f"No quota found for scratch path '{scratch_path}'.",
                               show_back_button=True)

    if app.debug and quota:
        import json
        logger.debug(f"Raw VAST scratch quota response:\n{json.dumps(quota, indent=2, default=str)}")

    quota_display = _format_quota_for_display(quota)

    return render_template('dashboard.html',
                           current_user=current_user,
                           displayed_user=None,
                           is_search=False,
                           debug_mode=app.debug,
                           quota=quota_display,
                           heading='Scratch Quota')


_HIDDEN_QUOTAS = 'cmu14, cmustaff, eceitstest, gpggrp, trialusers, trace-dev, pscstaff'


@app.route('/admin/quotas')
def admin_quotas():
    """Admin quota list — all VAST quotas, restricted to admin_group members."""
    current_user = get_current_user()

    if not app.debug and not current_user:
        abort(403, "Authentication failed - REMOTE_USER not set")

    if not app.debug and not _check_admin_access(current_user):
        logger.warning(f"User '{current_user}' attempted to access /admin/quotas without permission")
        abort(403, "You do not have permission to view this page.")

    # Staff/test quotas left off the list ([admin] hidden_quotas, comma-separated short names);
    # their pages at /admin/quota/<id> still work.
    hidden = {n.strip().lower() for n in config.get('admin', 'hidden_quotas', _HIDDEN_QUOTAS).split(',') if n.strip()}
    quotas = [q for q in get_all_quotas() if _quota_label(q).lower() not in hidden]
    quotas.sort(key=lambda q: (-(q['usage_pct'] or 0), q['path'] or ''))     # fullest first
    return render_template('admin_quotas.html', current_user=current_user,
                           debug_mode=app.debug, quotas=quotas)


@app.route('/admin/quota/<int:quota_id>')
def admin_quota_detail(quota_id):
    """Admin quota detail — full dashboard for any quota by ID."""
    current_user = get_current_user()

    if not app.debug and not current_user:
        abort(403, "Authentication failed - REMOTE_USER not set")

    if not app.debug and not _check_admin_access(current_user):
        logger.warning(f"User '{current_user}' attempted to access /admin/quota/{quota_id} without permission")
        abort(403, "You do not have permission to view this page.")

    quota = get_quota_by_id(quota_id)

    if not quota:
        return render_template('error.html',
                               error_message=f"No quota found with ID {quota_id}.",
                               show_back_button=True)

    quota_display = _format_quota_for_display(quota)
    return render_template('dashboard.html',
                           current_user=current_user,
                           displayed_user=None,
                           is_search=False,
                           debug_mode=app.debug,
                           quota=quota_display,
                           heading=_quota_label(quota_display),
                           back_url='/admin/quotas', back_label='All quotas')


# Scratch age summary: the Catalog query takes over a minute (longer than the
# Apache timeout), so it runs in a background thread and the page polls.
# Keyed by days. The Catalog itself only refreshes every 30 min.

# Built every 12 hours by scratch-summary.timer (scripts/build_scratch_summary.py);
# this page only reads the file, so it loads instantly and never queries the Catalog.
_SUMMARY_FILE = config.get('scratch_summary', 'file', '/var/lib/vast-quota-web/scratch_summary.json')
_SUMMARY_INTERVAL_H = config.getint('scratch_summary', 'interval_hours', 12)
_SUMMARY_HOURS = (0, 12)        # local build times (HH:30), must match scratch-summary.timer
_summary_cache = {'mtime': None, 'data': None}


def _load_scratch_summary():
    """Saved summary dict, or None if no build has run yet. Re-read only when the file changes."""
    try:
        mtime = os.path.getmtime(_SUMMARY_FILE)
    except OSError:
        return None
    if mtime != _summary_cache['mtime']:
        try:
            with open(_SUMMARY_FILE, encoding='utf-8') as fh:
                data = json.load(fh)
        except (OSError, ValueError) as e:
            logger.error(f"Unreadable scratch summary {_SUMMARY_FILE}: {e}")
            return _summary_cache['data']
        _summary_cache.update(mtime=mtime, data=data)
    return _summary_cache['data']


def _next_summary_build(now):
    from datetime import datetime, timedelta
    t = datetime.fromtimestamp(now)
    for day in (0, 1):
        for h in _SUMMARY_HOURS:
            cand = (t + timedelta(days=day)).replace(hour=h, minute=30, second=0, microsecond=0)
            if cand > t:
                return cand.timestamp()
    return None


@app.route('/admin/scratch-files')
def admin_scratch_files():
    """Admin view: per-user scratch usage split at N days old (by creation time), built every 12 h."""
    current_user = _require_admin('/admin/scratch-files')
    data = _load_scratch_summary() or {}
    rows = data.get('rows')
    days = data.get('days', config.getint('scratch_summary', 'days', 30))

    totals = None
    if rows:
        totals = {k: sum(r[k] for r in rows)
                  for k in ('old_files', 'old_bytes', 'new_files', 'new_bytes', 'total_bytes')}
    now = time.time()
    built_at = data.get('built_at')
    stale = bool(built_at) and now - built_at > 1.5 * _SUMMARY_INTERVAL_H * 3600
    failed = bool(data.get('last_error')) and (data.get('last_attempt_at') or 0) >= (built_at or 0)
    runs = _purge_reports()
    return render_template('admin_scratch_files.html',
                           current_user=current_user,
                           debug_mode=app.debug,
                           days=days,
                           rows=rows,
                           totals=totals,
                           summary=data,
                           now=now,
                           next_build=_next_summary_build(now),
                           interval_h=_SUMMARY_INTERVAL_H,
                           stale=stale,
                           failed=failed,
                           runs=runs,
                           running=_purge_running(),
                           reports_dir=_PURGE_REPORTS_DIR)


_PURGE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'deploy', 'scratch-purge')


def _require_admin(page):
    current_user = get_current_user()
    if not app.debug and not current_user:
        abort(403, "Authentication failed - REMOTE_USER not set")
    if not app.debug and not _check_admin_access(current_user):
        logger.warning(f"User '{current_user}' attempted to access {page} without permission")
        abort(403, "You do not have permission to view this page.")
    return current_user


def _purge_tarball():
    """Newest packaged scratch-purge tarball in deploy/scratch-purge/dist, or None."""
    import glob
    files = glob.glob(os.path.join(_PURGE_DIR, 'dist', 'scratch-purge-*.tar.gz'))
    return max(files, key=os.path.getmtime) if files else None


# Daily file lists uploaded by the purge host (sftp as purge-upload):
#   deletion_list_YYYY-MM-DD.json     summary (what the page lists)
#   deletion_list_YYYY-MM-DD.csv.gz   every file: status,path,owner,size_bytes,created,eligible_after,reason
#   report_YYYY-MM-DD.txt             the text report
# Kept 365 days on this host (systemd-tmpfiles, /etc/tmpfiles.d/scratch-purge-reports.conf).
_PURGE_REPORTS_DIR = config.get('scratch_purge', 'reports_dir', '/var/lib/scratch-purge-reports')
_PURGE_PREVIEW_ROWS = 1000
_PURGE_STATUSES = ('deleted', 'would_delete', 'skipped', 'gone', 'tomorrow')
_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def _purge_reports():
    """Newest-first list of uploaded runs, from their .json summaries."""
    import glob
    runs = []
    for path in glob.glob(os.path.join(_PURGE_REPORTS_DIR, 'deletion_list_*.json')):
        try:
            with open(path, encoding='utf-8') as fh:
                meta = json.load(fh)
        except (OSError, ValueError) as e:
            logger.warning(f"Unreadable purge summary {path}: {e}")
            continue
        day = meta.get('date', '')
        if not _DATE_RE.match(day):
            continue
        csv_path = _purge_report_path(day, 'csv')
        meta['has_csv'] = os.path.exists(csv_path)
        meta['csv_gz_bytes'] = os.path.getsize(csv_path) if meta['has_csv'] else 0
        meta['has_txt'] = os.path.exists(_purge_report_path(day, 'txt'))
        if meta.get('duration_s') is None:
            # Runs before 2026-12-03 didn't record it: upload time - start time is within seconds.
            try:
                from datetime import datetime
                meta['duration_s'] = max(0, round(os.path.getmtime(path)
                                                  - datetime.fromisoformat(meta['run_at']).timestamp()))
            except (KeyError, ValueError, TypeError, OSError):
                pass
        runs.append(meta)
    return sorted(runs, key=lambda m: m['date'], reverse=True)


# A run uploads running.json when it starts and removes it when it finishes (even on
# failure). One older than this is left over from a run that was killed.
_PURGE_RUNNING_STALE_S = 3 * 3600


def _purge_running():
    """The in-progress run (dict) from running.json, or None."""
    from datetime import datetime
    path = os.path.join(_PURGE_REPORTS_DIR, 'running.json')
    try:
        with open(path, encoding='utf-8') as fh:
            info = json.load(fh)
        started = datetime.fromisoformat(info['started_at']).timestamp()
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as e:
        logger.warning(f"Unreadable purge running marker {path}: {e}")
        return None
    info['started_ts'] = started
    info['elapsed_s'] = max(0, time.time() - started)
    info['stale'] = info['elapsed_s'] > _PURGE_RUNNING_STALE_S
    return info


def _purge_report_path(day, kind):
    """Path of one run's file; `day` must already be validated as YYYY-MM-DD."""
    name = f"deletion_list_{day}.csv.gz" if kind == 'csv' else f"report_{day}.txt"
    return os.path.join(_PURGE_REPORTS_DIR, name)


def _valid_day(day):
    if not _DATE_RE.match(day):
        abort(404)
    return day


@app.route('/admin/scratch-purge')
def admin_scratch_purge():
    """Daily runs are listed on /admin/scratch-files; kept for old links and report emails."""
    _require_admin('/admin/scratch-purge')
    return redirect('/admin/scratch-files#purge-runs')


@app.route('/admin/scratch-purge/install')
def admin_scratch_purge_install():
    """Install instructions (deploy/scratch-purge/README.md) and the packaged tarball."""
    current_user = _require_admin('/admin/scratch-purge/install')
    try:
        with open(os.path.join(_PURGE_DIR, 'README.md'), encoding='utf-8') as fh:
            readme = fh.read()
    except OSError:
        abort(404, "scratch-purge README not found on this server.")
    tarball = _purge_tarball()
    return render_template('admin_scratch_purge_install.html', current_user=current_user,
                           debug_mode=app.debug, readme=readme,
                           tarball=os.path.basename(tarball) if tarball else None)


@app.route('/admin/scratch-purge/<day>/files.csv')
def admin_scratch_purge_csv(day):
    """Download one run's full file list as plain CSV (decompressed on the fly)."""
    import gzip
    from flask import Response, stream_with_context
    _require_admin('/admin/scratch-purge/csv')
    path = _purge_report_path(_valid_day(day), 'csv')
    if not os.path.exists(path):
        abort(404, f"No file list for {day}.")

    def gen():
        with gzip.open(path, 'rb') as fh:
            while True:
                chunk = fh.read(1 << 20)
                if not chunk:
                    break
                yield chunk
    return Response(stream_with_context(gen()), mimetype='text/csv',
                    headers={'Content-Disposition': f'attachment; filename=scratch_purge_{day}.csv'})


@app.route('/admin/scratch-purge/<day>/files.csv.gz')
def admin_scratch_purge_csv_gz(day):
    """Download one run's full file list as stored (gzipped CSV, ~9x smaller)."""
    from flask import send_file
    _require_admin('/admin/scratch-purge/csv.gz')
    path = _purge_report_path(_valid_day(day), 'csv')
    if not os.path.exists(path):
        abort(404, f"No file list for {day}.")
    return send_file(path, mimetype='application/gzip', as_attachment=True,
                     download_name=f"scratch_purge_{day}.csv.gz")


@app.route('/admin/scratch-purge/<day>/report.txt')
def admin_scratch_purge_txt(day):
    from flask import send_file
    _require_admin('/admin/scratch-purge/report')
    path = _purge_report_path(_valid_day(day), 'txt')
    if not os.path.exists(path):
        abort(404, f"No report for {day}.")
    return send_file(path, mimetype='text/plain; charset=utf-8', as_attachment=False,
                     download_name=f"scratch_purge_report_{day}.txt")


@app.route('/admin/scratch-purge/<day>')
def admin_scratch_purge_run(day):
    """First rows of one run's file list, optionally filtered by status."""
    import csv
    import gzip
    current_user = _require_admin('/admin/scratch-purge/run')
    path = _purge_report_path(_valid_day(day), 'csv')
    if not os.path.exists(path):
        abort(404, f"No file list for {day}.")
    status = request.args.get('status', '')
    if status and status not in _PURGE_STATUSES:
        abort(400, "Unknown status.")
    meta = next((r for r in _purge_reports() if r['date'] == day), {})
    rows, more = [], False
    with gzip.open(path, 'rt', encoding='utf-8', newline='') as fh:
        for r in csv.DictReader(fh):
            if status and r['status'] != status:
                continue
            if len(rows) >= _PURGE_PREVIEW_ROWS:
                more = True
                break
            r['size_bytes'] = int(r['size_bytes'] or 0)
            rows.append(r)
    return render_template('admin_scratch_purge_run.html', current_user=current_user,
                           debug_mode=app.debug, day=day, meta=meta, rows=rows, more=more,
                           status=status, statuses=_PURGE_STATUSES, limit=_PURGE_PREVIEW_ROWS)


@app.route('/admin/scratch-purge/download')
def admin_scratch_purge_download():
    from flask import send_file
    _require_admin('/admin/scratch-purge/download')
    tarball = _purge_tarball()
    if not tarball:
        abort(404, "No scratch-purge package on this server.")
    return send_file(tarball, mimetype='application/gzip', as_attachment=True,
                     download_name=os.path.basename(tarball))


@app.route('/health')
def health_check():
    """Health check endpoint (no auth required)."""
    return {'status': 'healthy'}, 200

def _abort_message(e, default):
    """The message passed to abort(), or `default` if it was Werkzeug's stock text."""
    desc = getattr(e, 'description', '') or ''
    stock = type(e).description if hasattr(type(e), 'description') else ''
    return desc if desc and desc != stock else default


@app.errorhandler(400)
def bad_request(e):
    return render_template('error.html', error_message=_abort_message(e, "Bad request."),
                           show_back_button=True), 400

@app.errorhandler(403)
def forbidden(e):
    msg = _abort_message(e, "You do not have permission to view this page.")
    return render_template('error.html', error_message=msg, show_back_button=True), 403

@app.errorhandler(404)
def not_found(e):
    return render_template('error.html', error_message=_abort_message(e, "Page not found."),
                           show_back_button=True), 404

@app.errorhandler(500)
def internal_error(e):
    logger.error(f"Internal error: {e}", exc_info=True)
    return render_template('error.html', 
                         error_message="An internal error occurred."), 500

if __name__ == '__main__':
    # Get configuration from config file
    port = config.getint('flask', 'port', 5001)
    host = config.get('flask', 'host', '0.0.0.0')
    debug = config.getboolean('flask', 'debug', True)

    logger.info(f"Starting Flask app on {host}:{port} (debug={debug})")
    app.run(debug=debug, host=host, port=port)
