"""Grouper WS REST API client for group membership lookups"""
import logging
import os
import requests
import config

logger = logging.getLogger(__name__)


class GrouperUnavailable(Exception):
    """Grouper could not be queried (config, network, or HTTP error).

    Distinct from "no groups found": callers must not treat this as an empty answer.
    The full error is logged here; keep it out of user-facing messages.
    """


def _get_auth():
    username = config.get('grouper', 'username', 'trace-gro-svc')
    password = os.environ.get('GROUPER_PASSWORD', '')
    if not password:
        raise ValueError("GROUPER_PASSWORD environment variable is not set")
    return (username, password)


def get_grouper_group(andrew_id):
    """
    Return the TRACE group name (leaf of the configured stem) for the user.

    Returns:
        str: the leaf group name, e.g. 'acmegroup'
        None: the user is in no group under the stem

    Raises:
        GrouperUnavailable: Grouper could not be queried
    """
    try:
        base_url = config.get(
            'grouper', 'base_url',
            'https://grouper.andrew.cmu.edu/grouper-ws/servicesRest/v2_5_600'
        )
        stem = config.get('grouper', 'stem', 'Apps:XRAS:trace_groups')
        auth = _get_auth()

        url = f"{base_url}/subjects/{andrew_id}/groups"
        params = {
            'wsStemLookup[stemName]': stem,
            'stemScope': 'ALL_IN_SUBTREE',
        }
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }

        response = requests.get(
            url, params=params, auth=auth, headers=headers, timeout=15
        )
        response.raise_for_status()

        data = response.json()
        ws_groups = data.get('WsGetGroupsLiteResult', {}).get('wsGroups', [])
        logger.debug("Grouper groups for %s: %s", andrew_id, ws_groups)

        for g in ws_groups or []:
            display_name = g.get('displayName', '')
            if display_name.startswith('Apps:XRAS:trace_groups:'):
                return display_name.split(':')[-1]

        return None

    except Exception as e:
        logger.error("Grouper lookup failed for user %r: %s", andrew_id, e, exc_info=True)
        raise GrouperUnavailable(str(e)) from e


def user_in_grouper_group(andrew_id, group_name):
    """
    Check if a user is a member of a specific Grouper group.

    Args:
        andrew_id: Andrew ID to check (e.g. 'rwalsh')
        group_name: Full colon-delimited Grouper group name
                    (e.g. 'Community:Department:ChemE:admins')

    Returns:
        bool: True if the user is a member, False if Grouper confirms they are not

    Raises:
        GrouperUnavailable: Grouper could not be queried. Callers deciding access
        must treat this as "no access", never as "member".
    """
    try:
        base_url = config.get(
            'grouper', 'base_url',
            'https://grouper.andrew.cmu.edu/grouper-ws/servicesRest/v2_5_600'
        )
        auth = _get_auth()

        url = f"{base_url}/subjects/{andrew_id}/groups"
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }

        response = requests.get(url, auth=auth, headers=headers, timeout=15)
        response.raise_for_status()

        data = response.json()
        ws_groups = data.get('WsGetGroupsLiteResult', {}).get('wsGroups') or []

        for g in ws_groups:
            if g.get('name') == group_name or g.get('displayName') == group_name:
                return True

        return False

    except Exception as e:
        logger.error("Grouper membership check failed for user %r in %r: %s",
                     andrew_id, group_name, e, exc_info=True)
        raise GrouperUnavailable(str(e)) from e
