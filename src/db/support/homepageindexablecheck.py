#!/usr/bin/env python3
import sys
import os
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(os.path.dirname(SCRIPT_DIR))
from common.utils import check_a_site_can_be_indexed, HOME_PAGE, SSH_COMMAND

# Purpose: Check whether a given home page is indexable or not, using the 
# check_a_site_can_be_indexed function, and show the response.

# Usage:
# Run against dev (needs dev env to be running):
# ./homepageindexablecheck.py --home https://michael-lewis.com/
# Run against prod:
# ./homepageindexablecheck.py --home https://michael-lewis.com/ --env prod

# moderator_action_reason ordered by frequency
# Those marked with * require human input/judgement so it is not possible to automate
# * Not a personal website	928
# Site not responding	340
# * Reason not listed	162
# Indexing blocked by robots.txt	78
# * Not actively maintained	51
# * No content	40
# * Site breaches Terms of Use	39
# * Domain expired	32
# Site responding with a 403	14
# * Shared domain	10
# Certificate common name invalid	3
# * Certificate expired	1
# Site responding with a 502	3
# Site responding with a 401	1
# Site responding with a 429	1
# Site responding with a 400	1
# Site responding with a 503	1
# Site responding with a 520	1
# Home page exceeds DOWNLOAD_MAXSIZE	1
# * Site reported searchmysite.net as a badbot to blocklist.de	1

# Examples:
# Indexable
#   https://michael-lewis.com/
# Site not responding: ConnectionLost
#   https://www.merseytart.com/
# Site not responding: DNSLookupError
#   https://blog.terminal.pink/
# Site not responding: NoRouteError
#   ...
# Site not responding: DownloadTimeoutError
#   https://orchidfriends.com/
# Site not responding: DownloadFailedError
#   https://tinygarden.me/
# Site not responding: DownloadConnectionRefusedError
#   https://remo.org/
# Indexing blocked by robots.txt
#   https://christinahendricks.ca/
# Site responding with a 403
#   https://benrmatthews.com/
# Site responding with a 404
#   https://metamorphosis.neocities.org/
# Site responding with a 429
#   https://danyk.cz/
# Site responding with a 401
#   https://www.joshualiu.org/
# Certificate common name invalid
#   https://mattgreer.dev/
# Site responding with a 502
#   https://jeremybassetti.com/
# Home page exceeds DOWNLOAD_MAXSIZE
#   https://martinheinz.dev/
# Home page mismatch
#   https://michaelianlewis.com/

indexable, message = check_a_site_can_be_indexed(SSH_COMMAND, HOME_PAGE)

print("{}: {}, {}".format(HOME_PAGE, indexable, message))
