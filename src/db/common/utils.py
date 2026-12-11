import json
import os
import psycopg2
import psycopg2.extras
import tldextract
import argparse
import subprocess
import re
import shlex
from urllib.request import urlopen
from urllib.parse import urljoin

# Command line argument parsing
parser = argparse.ArgumentParser(description='Utilities for searchmysite.net.', epilog='Needs access to prod, or for there to be a dev env running.')
parser.add_argument('--env', choices=['dev', 'prod'], default='dev', help='environment to query (default: dev)')
parser.add_argument('--update', default=False, action="store_true", help='make any data updates (default: False)')
parser.add_argument('--home', default=None, help='home page URL to check (default: None)')
args = parser.parse_args()

DATABASE_HOST = '128.140.125.52' if args.env == 'prod' else 'db'
SOLR_URL = 'http://128.140.125.52:8983/solr/content/' if args.env == 'prod' else 'http://localhost:8983/solr/content/'
SSH_COMMAND = ['ssh', 'root@' + DATABASE_HOST] if args.env == 'prod' else None
HOME_PAGE = args.home if args.home else None

# Database details
# Get database password from ../../.env
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD")
if not POSTGRES_PASSWORD:
    with open('../../.env') as f:
        for line in f:
            if '=' in line and not line.startswith('#'):
                key, value = line.strip().split('=')
                if key == 'POSTGRES_PASSWORD': POSTGRES_PASSWORD = value

# Return appropriate db connection (prod or dev)
def get_db():
    conn = psycopg2.connect(host=DATABASE_HOST, dbname="searchmysitedb", user="postgres", password=POSTGRES_PASSWORD)
    return conn

def get_args():
    return args

# Solr queries
solr_domains_with_home_page = "select?fl=domain,url&fq=is_home%3Atrue&q=domain%3A*&sort=domain%20asc&rows=10000"
solr_domains_with_or_without_home = "select?facet.field=domain&facet.limit=10000&facet.sort=index&facet.mincount=1&facet=true&fq=relationship%3Aparent&indent=true&q.op=OR&q=*%3A*&rows=0&useParams="

# SQL

sql_select_all_domains = 'SELECT * FROM tblDomains;' # This returns all domains, even pending ones or moderator rejected or indexing disabled

sql_select_indexing_log_message = "SELECT domain, message FROM tblIndexingLog WHERE domain IN ((%s)) AND status = 'COMPLETE' ORDER BY timestamp DESC LIMIT 1;"

sql_select_moderator_action_reason = "SELECT domain, home_page FROM tblDomains WHERE moderator_action_reason = (%s);"

# This is a version of ../../web/content/dynamic/searchmysite/sql.py modified to include other fields - if that is updated this should be too
sql_select_indexed_domains = "SELECT d.domain, d.home_page, l.tier FROM tblDomains d INNER JOIN tblListingStatus l ON d.domain = l.domain WHERE d.indexing_enabled = TRUE AND l.status = 'ACTIVE' ORDER BY domain;"

# These are copied from ../../web/content/dynamic/searchmysite/sql.py - if they are updated these should be too
sql_select_domains_allowing_subdomains = "SELECT setting_value FROM tblSettings WHERE setting_name = 'domain_allowing_subdomains';"
sql_insert_domain = "INSERT INTO tblDomains "\
    "(domain, home_page, domain_first_submitted, category, include_in_public_search, indexing_type) "\
    "VALUES ((%s), (%s), NOW(), (%s), TRUE, 'spider/default');"
sql_insert_basic_listing = "INSERT INTO tblListingStatus (domain, tier, status, status_changed, pending_state, pending_state_changed) "\
    "VALUES ((%s), (%s), 'PENDING', NOW(), 'MODERATOR_REVIEW', NOW());"
sql_update_basic_approved = "UPDATE tblListingStatus "\
    "SET status = 'ACTIVE', status_changed = NOW(), pending_state = NULL, pending_state_changed = NOW(), listing_start = NOW(), listing_end = NOW() + (SELECT listing_duration FROM tblTiers WHERE tier = 1) "\
    "WHERE domain = (%s) AND status = 'PENDING' AND tier = 1 AND pending_state = 'MODERATOR_REVIEW'; "\
    "UPDATE tblDomains SET "\
    "moderator_approved = TRUE, "\
    "moderator = (%s), "\
    "full_reindex_frequency = tblTiers.default_full_reindex_frequency, "\
    "incremental_reindex_frequency = tblTiers.default_incremental_reindex_frequency, "\
    "indexing_page_limit = tblTiers.default_indexing_page_limit, "\
    "content_chunks_limit = tblTiers.default_content_chunks_limit, "\
    "on_demand_reindexing = tblTiers.default_on_demand_reindexing, "\
    "api_enabled = tblTiers.default_api_enabled, "\
    "indexing_enabled = TRUE, "\
    "indexing_status = 'PENDING', "\
    "indexing_status_changed = NOW() "\
    "FROM tblTiers WHERE tblTiers.tier = 1 and tblDomains.domain = (%s);"

# Functions called externally

def convert_list_of_dicts_to_list_of_domains(list_of_dicts):
    list_of_domains = []
    for dict in list_of_dicts:
        list_of_domains.append(dict['domain'])
    return list_of_domains

def get_solr_domains_with_a_home_page():
    solr_domains = []
    connection = urlopen(SOLR_URL + solr_domains_with_home_page)
    response = json.load(connection)
    results = response['response']['docs']
    for result in results:
        solr_domain = {}
        solr_domain['domain'] = result['domain']
        solr_domain['url'] = result['url']
        solr_domains.append(solr_domain)
    return solr_domains

def get_solr_domains_with_or_without_home():
    solr_domains = []
    connection = urlopen(SOLR_URL + solr_domains_with_or_without_home)
    response = json.load(connection)
    results = response['facet_counts']['facet_fields']['domain']
    for result in results:
        if isinstance(result, str):
            solr_domains.append(result) # result is a list of domains and counts like ["0d.be",50,"0xfab1.net",50,...] so just take the domains
    return solr_domains

def get_indexing_log_message(domain):
    message = ""
    conn = get_db()
    cursor = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
    cursor.execute(sql_select_indexing_log_message, (domain, ))
    result = cursor.fetchone()
    if result and 'domain' in result and result['domain']:
        message = result['message']
    return message

def select_all_domains():
    all_domains = []
    conn = get_db()
    cursor = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
    cursor.execute(sql_select_all_domains)
    results = cursor.fetchall()
    for result in results:
        all_domains.append(result['domain'])
    return all_domains

def insert_domain(domain, home_page, category, tier):
    conn = get_db()
    cursor = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
    cursor.execute(sql_insert_domain, (domain, home_page, category))
    cursor.execute(sql_insert_basic_listing, (domain, tier))
    conn.commit()

def approve_domain(domain, moderator):
    conn = get_db()
    cursor = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
    cursor.execute(sql_update_basic_approved, (domain, moderator, domain))
    conn.commit()

def get_moderator_approved_false(message):
    indexing_blocked_by_robotstxt = []
    conn = get_db()
    cursor = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
    cursor.execute(sql_select_moderator_action_reason, (message, ))
    results = cursor.fetchall()
    for result in results:
        indexing_blocked_by_robotstxt.append((result['home_page'], result['domain']))
    return indexing_blocked_by_robotstxt

# This is based on ../../web/content/dynamic/searchmysite/adminutils.py - if that is updated this should be too
# It returns a list of dicts though, rather than a list of domains
def select_indexed_domains():
    indexed_domains = []
    conn = get_db()
    cursor = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
    cursor.execute(sql_select_indexed_domains)
    results = cursor.fetchall()
    for result in results:
        indexed_domain = {}
        indexed_domain['domain'] = result['domain']
        indexed_domain['home_page'] = result['home_page']
        indexed_domain['tier'] = result['tier']
        indexed_domains.append(indexed_domain)
    return indexed_domains

# This is copied from ../../web/content/dynamic/searchmysite/adminutils.py - if that is updated this should be too
def extract_domain(url):
    # Get the domain from the URL
    if not url: url = ""
    # returns subdomain, domain, suffix, is_private=True|False), also registered_domain (domain+'.'+suffix) and fqdn (subdomain+'.'+domain+'.'+suffix)
    tld = tldextract.extract(url)
    domain = tld.top_domain_under_public_suffix
    if tld.domain == 'localhost' and tld.suffix == '': # special case for localhost which has tld.registered_domain = ''
        domain = tld.domain
    domain = domain.lower() # lowercase the domain to help prevent duplicates
    # Look up list of domains which allow subdomains from database
    domains_allowing_subdomains = []
    conn = get_db()
    cursor = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
    cursor.execute(sql_select_domains_allowing_subdomains)
    results = cursor.fetchall()
    for result in results:
        domains_allowing_subdomains.append(result['setting_value'])
    # Add subdomain if in domains_allowing_subdomains
    if domain in domains_allowing_subdomains: # special domains where a site can be on a subdomain
        if tld.subdomain and tld.subdomain != "":
            domain = tld.subdomain + "." + domain
    return domain

# This checks whether a site can be indexed, and returns a tuple of (indexable, message) 
# where indexable is True or False and message is a string explaining the result
# This function is appears in the following places - if any of those are updated, this should be too:
# - src/db/common/utils.py
# - src/indexing/common/utils.py
# - src/web/content/dynamic/searchmysite/adminutils.py
#
# Notes:
# - ssh is either "ssh root@<ip>" or None - it should only be set when called from a locally run script which needs to run the commands on production
# - There are two cases where both a stdout response and a stderr warning are returned:
#   <404 ...> and "WARNING: Remote certificate is not valid for hostname ..."
#   and
#   <502 ...> and "502 Bad Gateway"
#   In the first case it is more useful to capture the warning first, hence the stderr warnings should be checked before the stdout response
#   But that means the 502 Bad Gateway should be picked up in the stderr warnings checks rather than the stdout response code checks
# - Unfortunately it looks like it is not possible to test for "Certificate expired" (ERR_CERT_DATE_INVALID) because 
#   the stdout response is '<200 {home_page}>\n' and there is no stderr
def check_a_site_can_be_indexed(ssh, home_page):
    if not home_page:
        return False, "No home page provided"
    # We want robots.txt to be loaded from the root of the site, e.g. if home_page is https://site/blog/
    # we want robots_url to be https://site/robots.txt rather than https://site/blog/robots.txt
    robots_url = urljoin(home_page, '/robots.txt')
    indexable = False
    message = ""
    user_agent = 'Mozilla/5.0 (compatible; SearchMySiteBot/1.0; +https://searchmysite.net)'
    accessibility_command = [
        'scrapy', 'shell',
        '-s', 'ROBOTSTXT_OBEY=True',
        '-s', 'USER_AGENT=' + user_agent,
        '-L', 'WARNING',
        home_page,
        '-c', "response if response else ''",
    ]
    indexability_command = [
        'scrapy', 'shell',
        '--nolog',
        robots_url,
        '-c', "__import__('protego').Protego.parse(response.text).can_fetch('{home_page}', '{user_agent}')".format(home_page=home_page, user_agent=user_agent)
    ]
    if ssh:
        docker = ['docker', 'exec', 'src-indexing-1']
        accessibility_command = ssh +[shlex.join(docker + accessibility_command)]
        indexability_command = ssh +[shlex.join(docker + indexability_command)]
    process_output = subprocess.run(accessibility_command, capture_output=True)
    response = process_output.stdout.decode()
    #print("response: {}".format(response))
    error = process_output.stderr.decode()
    #print("error: {}".format(error))
    if not error and response == '<200 {home_page}>\n'.format(home_page=home_page):
        if subprocess.run(indexability_command, capture_output=True).stdout.decode().strip() == 'True':
            indexable = True
            message = "Indexable"
        else:
            message = "Indexing blocked by robots.txt (although home page returns a 200 response)"
    # Actual home page is different from what was requested - it might be indexable if the new home page is on the same domain, but flagging as not indexable for manual confirmation
    elif not error and response.startswith('<200 '):
        match = re.search(r'<200 (https?://[^>]+)>', response)
        new_home_page = match.group(1) if match else response
        message = "Home page mismatch - requested {}, received {}".format(home_page, new_home_page)
    elif error:
        # ERR_CONNECTION_CLOSED
        if 'twisted.internet.error.ConnectionLost: Connection to the other side was lost in a non-clean fashion: Connection lost.' in error:
            message = "Site not responding: ConnectionLost"
        # DNS_PROBE_FINISHED_NXDOMAIN
        elif 'twisted.internet.error.DNSLookupError: DNS lookup failed: no results for hostname lookup: ' in error:
            message = "Site not responding: DNSLookupError"
        # ERR_ADDRESS_UNREACHABLE
        elif 'twisted.internet.error.NoRouteError: No route to host: 101: Network is unreachable.' in error:
            message = "Site not responding: NoRouteError"
        # ERR_CONNECTION_TIMED_OUT
        elif 'scrapy.exceptions.DownloadTimeoutError: User timeout caused connection failure.' in error:
            message = "Site not responding: DownloadTimeoutError"
        # ERR_CONNECTION_REFUSED
        elif 'scrapy.exceptions.DownloadConnectionRefusedError: Connection was refused by other side: 111: Connection refused.' in error:
            message = "Site not responding: DownloadConnectionRefusedError"
        # e.g. ERR_SSL_PROTOCOL_ERROR
        elif 'scrapy.exceptions.DownloadFailedError' in error:
            message = "Site not responding: DownloadFailedError"
        # ERR_CERT_COMMON_NAME_INVALID
        elif 'Remote certificate is not valid for hostname' in error: # [scrapy.core.downloader.tls] WARNING: Remote certificate is not valid for hostname ...
            message = "Certificate common name invalid"
        # 502 Bad Gateway
        elif '502 Bad Gateway' in error:
            message = "Site responding with a 502"
        elif '429 Unknown Status' in error:
            message = "Site responding with a 429"
        # [scrapy.downloadermiddlewares.httpcompression] WARNING: Ignored response <200 ...> because its body (...) exceeded DOWNLOAD_MAXSIZE (...) during decompression.
        elif 'exceeded DOWNLOAD_MAXSIZE' in error:
            message = "Home page exceeds DOWNLOAD_MAXSIZE"
        else:
            message = 'Unknown error: ' + error.splitlines()[-1] if error.splitlines() else 'Unknown error'
    elif response.startswith('<429 '):
        message = "Site responding with a 429"
    elif response.startswith('<404 '):
        message = "Site responding with a 404"
    elif response.startswith('<403 '):
        message = "Site responding with a 403"
    elif response.startswith('<401 '):
        message = "Site responding with a 401"
    else:
        if subprocess.run(indexability_command, capture_output=True).stdout.decode().strip() == 'False':
            message = "Indexing blocked by robots.txt"
        else:
            message = "Unknown response"
    return indexable, message
