#!/usr/bin/env python3
import sys
import os
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(os.path.dirname(SCRIPT_DIR))
from common.utils import get_moderator_approved_false, check_a_site_can_be_indexed, SSH_COMMAND

# Purpose: Get a list of sites that have been marked as "indexing disabled" for moderator_action_reason  
# and show their current indexability status with check_a_site_can_be_indexed.
# This can then be used to determine if the moderator_action_reason is still current.

# Usage:
# Run against dev (needs dev env to be running):
# ./indexingdisabledcheck.py
# Run against prod:
# ./indexingdisabledcheck.py --env prod

# The moderator_action_reason values that this script can check are current are:
# Site not responding
# Site not responding: ConnectionLost
# Site not responding: DNSLookupError
# Site not responding: NoRouteError
# Site not responding: DownloadTimeoutError
# Site not responding: DownloadFailedError
# Site not responding: DownloadConnectionRefusedError
# Indexing blocked by robots.txt
# Site responding with a 403
# Site responding with a 404
# Site responding with a 429
# Site responding with a 401
# Certificate common name invalid
# Site responding with a 502
# Home page exceeds DOWNLOAD_MAXSIZE
# Home page mismatch


def print_list(home_page_domain):
    for home_page, domain in home_page_domain:
        indexable, message = check_a_site_can_be_indexed(SSH_COMMAND, home_page)
        print("{domain} ({home_page}): {indexable}, {message}".format(domain=domain, home_page=home_page, indexable=indexable, message=message))

indexing_blocked_by_robotstxt = get_moderator_approved_false('Indexing blocked by robots.txt')
print_list(indexing_blocked_by_robotstxt)

site_not_responding = get_moderator_approved_false('Site not responding')
print_list(site_not_responding)

