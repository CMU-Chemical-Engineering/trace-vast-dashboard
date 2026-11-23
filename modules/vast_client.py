"""VAST API client wrapper"""
from modules.grouper_client import get_grouper_group
from modules.formatting import format_bytes
import config
import json
import os
import urllib3
from urllib3.exceptions import InsecureRequestWarning
from vastpy import VASTClient

urllib3.disable_warnings(category=InsecureRequestWarning)
proxy_url = config.get('vast','proxy','http://proxy.cmu.edu:3128')

_original_request = VASTClient.request

def _request_with_proxy(self, method, fields=None, data=None):
    pm = urllib3.ProxyManager(proxy_url, cert_reqs='CERT_NONE')

    # Prepare headers
    if self._token:
        headers = {'authorization': f"Api-Token {self._token}"}
    else:
        headers = urllib3.make_headers(basic_auth=f"{self._user}:{self._password}")

    if self._tenant:
        headers['X-Tenant-Name'] = self._tenant

    # JSON body
    if data:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(data).encode('utf-8')

    # fields only for GET requests
    if fields and method.upper() == 'GET':
        result = []
        for k, v in fields.items():
            if isinstance(v, list):
                result.extend((k, i) for i in v)
            else:
                result.append((k, v))
        fields = result
    else:
        fields = None  # POST/PUT should not use fields

    version_path = f'/{self._version}' if self._version else ''
    url = f'https://{self._address}/{self._url}{version_path}/'

    r = pm.request(method, url, headers=headers, fields=fields, body=data)

    if r.status not in [200, 201, 202, 204]:
        raise Exception(f"VAST request failed: {method} {url} {r.status} {r.data}")

    if 'application/json' in r.headers.get('Content-Type', '') and r.data:
        return json.loads(r.data.decode('utf-8'))
    return r.data

VASTClient.request = _original_request  # Optional: keep original in case you want it
VASTClient.request = _request_with_proxy

_client = None

def get_vast_client():
    global _client
    if _client is None:
        password = os.environ.get('TRACE_API_PASSWORD')
        if not password:
            raise RuntimeError("TRACE_API_PASSWORD env var not set")

        _client = VASTClient(
            user=config.get('vast', 'username', 'admin'),
            password=password,
            address=config.get('vast', 'address', '10.143.11.203'),
        )
    return _client

# Set your proxy URL
#proxy_url = config.get('vast', 'proxy','http://proxy.cmu.edu:3128')
#print(f"Using proxy: {proxy_url}")

# Monkey-patch urllib3.PoolManager globally
#_original_poolmanager_init = urllib3.PoolManager.__init__

#def _poolmanager_proxy_init(self, *args, **kwargs):
#    from urllib3 import ProxyManager
#    self._proxy_manager = ProxyManager(proxy_url, cert_reqs='CERT_NONE')
#    _original_poolmanager_init(self, *args, **kwargs)

#urllib3.PoolManager.__init__ = _poolmanager_proxy_init

# -----------------------------
# Now import vastpy
# -----------------------------
#from vastpy import VASTClient

# Your get_vast_client as before
#_client = None
#def get_vast_client():
#    global _client
#    if _client is None:
#        password = os.environ.get('TRACE_API_PASSWORD')
#        if not password:
#            raise RuntimeError("TRACE_API_PASSWORD environment variable is not set")
#
#        _client = VASTClient(
#            user=config.get('vast', 'username', 'admin'),
#            password=password,
#            address=config.get('vast','address', '10.143.11.203'),
#        )
#    return _client
#def get_vast_client():
#    """Get or create VAST client instance."""
#    global _client
#    if _client is None:
#
#        _client = VASTClient(
#            user=config.get('vast', 'username', 'admin'),
#            password=os.environ.get('TRACE_API_PASSWORD') or config.get('vast', 'password', '123456'),
#            address=config.get('vast', 'address', '10.143.11.203')
#        )
#    return _client

def get_user_groups(username, tenant_id=None):
    """
    Get groups for a user from VAST API.

    Args:
        username: The username to query (e.g., 'rwalsh')
        tenant_id: Optional tenant ID for multi-tenant environments

    Returns:
        dict: User information including groups, or None if user not found
        Example:
        {
            'username': 'rwalsh',
            'groups': ['users', 'developers', 'admins'],
            'gids': [1000, 2000, 3000],
            'group_count': 3,
            'uid': 1001,
            'leading_group_name': 'users',
            'quota_ids': [123, 456]
        }

    Raises:
        Exception: If API call fails
    """
    try:
        client = get_vast_client()

        # Query user using vastpy API
        # Build query parameters
        query_params = {'username': username}
        if tenant_id:
            query_params['tenant_id'] = tenant_id

        user = client.v5.users.query.get(**query_params)

        # API returns a dict with user information
        if user:
            # Extract quota IDs from quota objects
            quotas_raw = user.get('quotas', []) or user.get('quota_ids', [])
            if quotas_raw and isinstance(quotas_raw[0], dict):
                # quotas is a list of objects like [{'id': 6, 'name': 'Home'}]
                quota_ids = [q['id'] for q in quotas_raw if 'id' in q]
            else:
                # quotas is already a list of IDs
                quota_ids = quotas_raw

            return {
                'username': user.get('username', username),
                'name': user.get('name'),
                'groups': user.get('groups', []),
                'gids': user.get('gids', []),
                'group_count': user.get('group_count', 0),
                'uid': user.get('uid'),
                'leading_group_name': user.get('leading_group_name'),
                'leading_group_gid': user.get('leading_group_gid'),
                'primary_group_name': user.get('primary_group_name'),
                'sid': user.get('sid'),
                'context': user.get('context', 'aggregated'),
                'quota_ids': quota_ids
            }
        else:
            print(f"User '{username}' not found in VAST")
            return None

    except Exception as e:
        print(f"Error fetching user groups for '{username}': {e}")
        raise

def get_user_quota(username):
    """
    Get quota information for a specific user by querying their assigned quotas.
    Returns the full quota object from VAST API.

    Args:
        username: The username to query (e.g., 'rwalsh')

    Returns:
        dict: Full quota object from VAST API, or None if no quota found

    Raises:
        Exception: If API call fails
    """
    try:
        # First get user information to find their quota IDs
        user_info = get_user_groups(username)

        if not user_info:
            return None

        quota_ids = user_info.get('quota_ids', [])

        if not quota_ids or len(quota_ids) == 0:
            print(f"User '{username}' has no quotas assigned")
            return None

        # Get the first quota (primary quota)
        client = get_vast_client()
        quota_id = quota_ids[0]

        quota = client.quotas.get(id=quota_id)

        # Handle case where API returns a list instead of a single dict
        if isinstance(quota, list):
            quota = quota[0] if quota else None

        # Return the full quota object
        return quota

    except Exception as e:
        print(f"Error fetching quota for user '{username}': {e}")
        raise


def find_quota_by_group(group_name):
    """
    Find quotas in VAST that match a group name.

    Args:
        group_name: The Unix group name to search for

    Returns:
        dict: First matching quota, or None if not found
    """
    try:
        print(f"Getting Client")
        client = get_vast_client()

        print(f"client {client}")
        # Get all quotas
        print(f"Getting quotas")
        quotas = client.quotas.get()

        # Search for quotas where the name contains the group name
        for quota in quotas:
            quota_name = quota.get('name', '').lower()
            if group_name.lower() in quota_name:
                print(f"Found matching quota: '{quota.get('name')}'")
                return quota

        print(f"No quota found matching group '{group_name}'")
        return None

    except Exception as e:
        print(f"Error searching quotas for group '{group_name}': {e}")
        raise

def get_capacity_breakdown(quota_path):
    """
    Get capacity breakdown for subdirectories under a quota path.

    Args:
        quota_path: The path of the quota to analyze

    Returns:
        dict: Capacity breakdown with root data and subdirectory details
        Example:
        {
            'root': {
                'path': '/quota/path',
                'usable_bytes': 1000000000,
                'unique_bytes': 800000000,
                'logical_bytes': 1200000000,
                'drr': 1.2
            },
            'subdirectories': [
                {
                    'path': 'subdir1',
                    'usable_bytes': 500000000,
                    'unique_bytes': 400000000,
                    'logical_bytes': 600000000,
                    'drr': 1.2,
                    'percentage': 50.0
                }
            ]
        }
    """
    try:
        client = get_vast_client()
        capacity = client.capacity.get(path=quota_path)

        if not capacity:
            return None

        import logging as _log
        _logger = _log.getLogger(__name__)
        import json as _json
        _logger.debug(f"Capacity API full response:\n{_json.dumps(capacity, indent=2, default=str)}")

        result = {
            'root': None,
            'subdirectories': []
        }

        # Normalise quota_path — strip trailing slash for consistent matching
        quota_path = quota_path.rstrip('/')

        # Find the root entry by exact path match across both details and small_folders.
        # root_data is the VAST system total, not the queried path's data — do not use it.
        all_entries = list(capacity.get('details') or []) + list(capacity.get('small_folders') or [])
        root_data = None
        for entry in all_entries:
            if isinstance(entry, list) and len(entry) >= 2:
                if entry[0].rstrip('/') == quota_path:
                    root_data = entry[1].get('data') if isinstance(entry[1], dict) else None
                    break

        if not root_data or len(root_data) < 3:
            return None

        usable_bytes = root_data[0]
        unique_bytes = root_data[1]
        logical_bytes = root_data[2]

        # Calculate DRR for root
        drr = logical_bytes / usable_bytes if usable_bytes > 0 else 0

        result['root'] = {
            'path': quota_path,
            'usable_bytes': usable_bytes,
            'unique_bytes': unique_bytes,
            'logical_bytes': logical_bytes,
            'drr': drr
        }

        # Process subdirectories from both 'details' (large dirs) and 'small_folders'
        # — VAST splits entries between these two arrays based on size threshold.
        all_entries = list(capacity.get('details') or []) + list(capacity.get('small_folders') or [])
        for entry in all_entries:
            if not (isinstance(entry, list) and len(entry) >= 2):
                continue
            path = entry[0].rstrip('/')
            entry_data = entry[1]

            # Skip the root path itself
            if path == quota_path:
                continue

            if not isinstance(entry_data, dict) or 'data' not in entry_data:
                continue

            data = entry_data['data']
            if len(data) < 3:
                continue

            sub_usable = data[0]
            sub_unique = data[1]
            sub_logical = data[2]

            # Calculate relative path
            rel_path = path[len(quota_path):].lstrip('/') if path.startswith(quota_path) else path

            sub_drr = sub_logical / sub_usable if sub_usable > 0 else 0
            percentage = (sub_usable / usable_bytes * 100) if usable_bytes > 0 else 0

            result['subdirectories'].append({
                'path': rel_path,
                'usable_bytes': sub_usable,
                'unique_bytes': sub_unique,
                'logical_bytes': sub_logical,
                'drr': sub_drr,
                'percentage': percentage
            })

        result['subdirectories'].sort(key=lambda x: x['path'])

        return result

    except Exception as e:
        print(f"Error fetching capacity breakdown for '{quota_path}': {e}")
        import traceback
        traceback.print_exc()
        return None

def get_quota_by_path(path):
    """
    Find a VAST quota by its exact filesystem path.

    Args:
        path: The quota path to match (e.g. '/trace/scratch')

    Returns:
        dict: Quota object, or None if not found
    """
    try:
        client = get_vast_client()
        quotas = client.quotas.get()
        for quota in quotas:
            if quota.get('path') == path:
                return quota
        print(f"No quota found at path '{path}'")
        return None
    except Exception as e:
        print(f"Error fetching quota at path '{path}': {e}")
        raise


def get_scratch_quota():
    """
    Get the quota and capacity breakdown for the configured scratch path.

    Returns:
        dict: Complete quota information including capacity breakdown, or None
    """
    try:
        scratch_path = config.get('vast', 'scratch_path', '/trace/scratch')
        quota = get_quota_by_path(scratch_path)
        if not quota:
            return None

        quota_path = quota.get('path')
        if quota_path:
            capacity_breakdown = get_capacity_breakdown(quota_path)
            if capacity_breakdown:
                quota['capacity_breakdown'] = capacity_breakdown

        return quota
    except Exception as e:
        print(f"Error fetching scratch quota: {e}")
        import traceback
        traceback.print_exc()
        return None


def get_all_quotas():
    """
    Return all VAST quotas with basic usage stats for the admin list view.

    Returns:
        list[dict]: Sorted list of quota summary dicts, or empty list on error
    """
    try:
        client = get_vast_client()
        quotas = client.quotas.get()
        results = []
        for q in quotas:
            hard_limit = q.get('hard_limit')
            used_effective = q.get('used_effective_capacity') or q.get('used_effective')
            api_pct = q.get('percent_capacity')
            if api_pct is not None:
                usage_pct = float(api_pct)
            elif hard_limit and used_effective:
                usage_pct = used_effective / hard_limit * 100
            else:
                usage_pct = 0
            results.append({
                'id': q.get('id'),
                'name': q.get('name'),
                'path': q.get('path'),
                'hard_limit': hard_limit,
                'hard_limit_fmt': format_bytes(hard_limit),
                'used_effective': used_effective,
                'used_effective_fmt': format_bytes(used_effective),
                'usage_pct': round(usage_pct, 1),
                'state': q.get('state'),
            })
        results.sort(key=lambda x: x['path'] or '')
        return results
    except Exception as e:
        print(f"Error fetching all quotas: {e}")
        return []


def get_quota_by_id(quota_id):
    """
    Fetch a single VAST quota by numeric ID, including capacity breakdown.

    Args:
        quota_id: Integer quota ID

    Returns:
        dict: Full quota object with capacity_breakdown, or None if not found
    """
    try:
        client = get_vast_client()
        result = client.quotas.get(id=quota_id)
        if isinstance(result, list):
            result = result[0] if result else None
        if not result:
            return None
        quota_path = result.get('path')
        if quota_path:
            breakdown = get_capacity_breakdown(quota_path)
            if breakdown:
                result['capacity_breakdown'] = breakdown
        return result
    except Exception as e:
        print(f"Error fetching quota id={quota_id}: {e}")
        return None


def _catalog_query(path, filters, fields):
    """
    Run a VAST Catalog query through the VMS API (bigcatalogconfig/query_data)
    and yield one dict per row, following `next` links if the server pages.

    Args:
        path:    directory to search under (trailing slash added if missing)
        filters: dict like {'element_type': {'eq': 'FILE'},
                            'creation_time': {'lt': <epoch ms>}}
        fields:  list of Catalog column names to return
    """
    password = os.environ.get('TRACE_API_PASSWORD')
    if not password:
        raise RuntimeError("TRACE_API_PASSWORD env var not set")
    headers = urllib3.make_headers(
        basic_auth=f"{config.get('vast', 'username', 'admin')}:{password}")
    headers['Accept'] = 'application/json'

    # An unpaged query over all of scratch takes ~60 s and can return >100 MB.
    timeout = urllib3.Timeout(connect=30,
                              read=config.getint('vast', 'catalog_timeout', 600))
    pm = urllib3.ProxyManager(proxy_url, cert_reqs='CERT_NONE', timeout=timeout)

    if not path.endswith('/'):
        path += '/'
    url = f"https://{config.get('vast', 'address', '10.143.11.203')}/api/bigcatalogconfig/query_data/"
    params = {
        'path':      path,
        'fields':    ','.join(fields),
        'filters':   json.dumps(filters),
        'page_size': 100000,
    }
    while url:
        r = pm.request('GET', url, headers=headers, fields=params)
        if r.status != 200:
            raise Exception(f"VAST Catalog query failed ({r.status}): {r.data[:300]}")
        body = json.loads(r.data.decode('utf-8'))
        cols = body['prop_list']
        for rec in body['results']:
            yield dict(zip(cols, rec))
        url    = body.get('next')  # full URL incl. query string
        params = None


def _cutoff_ms(days):
    from datetime import datetime, timezone, timedelta
    return int((datetime.now(tz=timezone.utc) - timedelta(days=days)).timestamp() * 1000)


def _owner_resolver():
    """Return f(row) -> owner name, using Catalog names and falling back to uid lookup."""
    import pwd as _pwd
    uid_names = {}

    def resolve(f):
        owner = f.get('owner_name') or f.get('login_name')
        if owner:
            return owner
        uid = f.get('uid')
        if uid not in uid_names:
            try:
                uid_names[uid] = _pwd.getpwuid(uid).pw_name
            except (KeyError, TypeError):
                uid_names[uid] = str(uid)
        return uid_names[uid]
    return resolve


def get_old_scratch_files(days=30, scratch_path=None):
    """
    Return files under the scratch path created more than `days` days ago.

    Uses the VAST Catalog, which records each file's true creation time. NFSv3
    has no birth time, and st_ctime resets on chmod/chown/rename, so the
    filesystem can't answer this. The Catalog is built from snapshots (every
    30 min), so results can lag by up to about an hour; re-check a file on
    disk before deleting it.

    Returns:
        list[dict]: sorted by owner ASC then size DESC, each dict has:
            owner, path, size_bytes, size_human, created, age_days
    """
    from datetime import datetime, timezone

    scratch_path = scratch_path or config.get('vast', 'scratch_path', '/trace/scratch')
    now   = datetime.now(tz=timezone.utc)
    owner = _owner_resolver()
    rows  = []
    for f in _catalog_query(
            scratch_path,
            {'element_type': {'eq': 'FILE'}, 'creation_time': {'lt': _cutoff_ms(days)}},
            ['parent_path', 'name', 'size', 'owner_name', 'login_name', 'uid', 'creation_time']):
        created = datetime.fromisoformat(f['creation_time'].rstrip('Z')).replace(tzinfo=timezone.utc)
        size = f.get('size') or 0
        rows.append({
            'owner':      owner(f),
            'path':       f['parent_path'] + f['name'],
            'size_bytes': size,
            'size_human': format_bytes(size),
            'created':    created.strftime('%Y-%m-%d %H:%M:%S UTC'),
            'age_days':   (now - created).days,
        })

    rows.sort(key=lambda r: (r['owner'].lower(), -r['size_bytes']))
    return rows


def _trace_group_name(owner):
    """User's TRACE group(s) from Grouper as a display string ('' if none or on error)."""
    try:
        g = get_grouper_group(owner)
    except Exception:
        return ''
    if not g:
        return ''
    return ', '.join(g) if isinstance(g, (list, tuple)) else str(g)


def get_scratch_age_summary(days=30, scratch_path=None):
    """
    Per-owner totals of scratch files split at `days` days old (by creation time).

    Runs two Catalog queries in parallel (older / newer than the cutoff), each
    returning only owner and size.

    Returns:
        list[dict]: sorted by old_bytes DESC, each dict has:
            owner, group, old_files, old_bytes, new_files, new_bytes, total_bytes
            (group = the user's TRACE group from Grouper, '' if none)
    """
    from concurrent.futures import ThreadPoolExecutor

    scratch_path = scratch_path or config.get('vast', 'scratch_path', '/trace/scratch')
    cutoff = _cutoff_ms(days)
    fields = ['owner_name', 'login_name', 'uid', 'size']
    owner  = _owner_resolver()

    def tally(op):
        totals = {}
        for f in _catalog_query(scratch_path,
                                {'element_type': {'eq': 'FILE'}, 'creation_time': {op: cutoff}},
                                fields):
            t = totals.setdefault(owner(f), [0, 0])
            t[0] += 1
            t[1] += f.get('size') or 0
        return totals

    with ThreadPoolExecutor(max_workers=2) as ex:
        # old: age >= days (created at or before the cutoff); new: age < days
        old_f, new_f = ex.submit(tally, 'le'), ex.submit(tally, 'gt')
        old, new = old_f.result(), new_f.result()

    owners = set(old) | set(new)
    with ThreadPoolExecutor(max_workers=8) as ex:
        groups = dict(zip(owners, ex.map(_trace_group_name, owners)))

    rows = []
    for o in owners:
        of, ob = old.get(o, (0, 0))
        nf, nb = new.get(o, (0, 0))
        rows.append({'owner': o, 'group': groups[o], 'old_files': of, 'old_bytes': ob,
                     'new_files': nf, 'new_bytes': nb, 'total_bytes': ob + nb})
    rows.sort(key=lambda r: (-r['old_bytes'], r['owner'].lower()))
    return rows


def get_quota_for_user(andrew_id):
    """
    Get quota information for a specific user by:
    1. Query Grouper API for groups the user belongs to under the trace_groups stem
    2. Find the first group that matches a VAST quota
    3. Return matching quota details with capacity breakdown

    Args:
        andrew_id: The username/andrew_id to query

    Returns:
        dict: Complete quota information including capacity breakdown, or None if not found
    """
    try:
        # Step 1: Get group from Grouper
        print(f"Getting Grouper groups for '{andrew_id}'...")
        trace_group = get_grouper_group(andrew_id)

        if not trace_group:
            print(f"No Grouper groups found for user '{andrew_id}'")
            return None


        # Step 2: Use the group
        print(f"Using group: '{trace_group}'")

        # Step 3: Find quota matching this group
        quota = find_quota_by_group(trace_group)
        print(f"found quota {quota}")

        if not quota:
            return None

        # Step 4: Get capacity breakdown for this quota
        quota_path = quota.get('path')
        if quota_path:
            print(f"Fetching capacity breakdown for path: {quota_path}")
            capacity_breakdown = get_capacity_breakdown(quota_path)
            if capacity_breakdown:
                quota['capacity_breakdown'] = capacity_breakdown

        return quota

    except Exception as e:
        print(f"Error fetching quota for user '{andrew_id}': {e}")
        import traceback
        traceback.print_exc()
        return None
