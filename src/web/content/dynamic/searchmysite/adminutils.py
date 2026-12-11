from flask import current_app, request
import tldextract
import domcheck
import random, string
import psycopg2
import psycopg2.extras
import logging
from os import environ
import requests
import smtplib, ssl
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import stripe
from searchmysite.db import get_db
import searchmysite.solr
import searchmysite.sql
import config
import subprocess
import shlex
from urllib.parse import urljoin

smtp_server = environ.get('SMTP_SERVER')
smtp_port = environ.get('SMTP_PORT')
smtp_from_email = environ.get('SMTP_FROM_EMAIL')
smtp_from_password = environ.get('SMTP_FROM_PASSWORD')
smtp_to_email = environ.get('SMTP_TO_EMAIL')


# This returns a domain when given a URL, e.g. returns michael-lewis.com for https://www.michael-lewis.com/about/
# This is a crucial piece of code because it generates the primary key for each account in the system, 
# i.e. the key is domain which is generated from the user entered URL.
# There is a special case for some domains to allow subdomains. This is to allow more than one account from that domain,
# e.g. http://user1.github.io/ will return user1.github.io rather than github.io so the system will support a
# later http://user2.github.io/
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
    cursor.execute(searchmysite.sql.sql_select_domains_allowing_subdomains)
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


def select_indexed_domains():
    indexed_domains = []
    conn = get_db()
    cursor = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
    cursor.execute(searchmysite.sql.sql_select_indexed_domains)
    results = cursor.fetchall()
    for result in results:
        indexed_domains.append(result['domain'])
    return indexed_domains

# Returns the most recent completed indexing message from the indexing log, or NEW if none
def get_most_recent_indexing_log_message(domain):
    conn = get_db()
    cursor = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
    cursor.execute(searchmysite.sql.sql_select_indexing_log_message, (domain,))
    last_indexing_log_message = cursor.fetchone()
    if last_indexing_log_message:
        message = last_indexing_log_message['message']
    else:
        message = 'NEW'
    return message

# Get the actual host URL, for use in links which need to contain the servername and protocol
# This will be 'http://127.0.0.1:5000/' if run in Flask and 'http://127.0.0.1:8080/' if run in Apache httpd + mod_wsgi
# If run behind a reverse proxy, production will also be 'http://127.0.0.1:8080/', 
# but the proxy must be explicitly configured to set the original host in X-Forwarded-Host so the proper value can be returned
def get_host(url, headers):
    current_app.logger.debug('request.headers: {}'.format(headers))
    forwarded_host = headers.get('X-Forwarded-Host')
    if url.startswith('http://127.0.0.1:8080/') and forwarded_host:
        url = url.replace('http://127.0.0.1:8080/', 'https://' + forwarded_host + '/', 1)
    return(url)

def generate_validation_key(no_of_digits):
    validation_key = ''.join(random.choice(string.ascii_uppercase + string.ascii_lowercase + string.digits) for _ in range(no_of_digits))
    return validation_key

# This checks domain ownership (Domain Control Validation - DCV) via https://pypi.org/project/domcheck/
# If it succeeds it returns the string "DCV"
# Note that domain is usually the subdomain, e.g. searchmysite.net, 
# except for those on the list of domain allowing subdomains, e.g. username.github.io
# However, some people put their sites on subdomains which aren't on the list of domains allowing subdomains, 
# e.g. searchmysite.net has its blog at blog.searchmysite.net,
# So to allow for those, if validation initially fails on the domain, it tries again on subdomain.domain
def check_for_validation_key(home_page, domain, prefix, validation_key):
    current_app.logger.debug('checking for validation key on domain {}, prefix {}, validation_key {}'.format(domain, prefix, validation_key))
    validation_method = ""
    if domcheck.check(domain, prefix, validation_key):
        validation_method = "DCV"
    else:
        subdomain = tldextract.extract(home_page).subdomain + '.' + domain
        current_app.logger.info('checking for validation key again with subdomain {}'.format(subdomain))
        if domcheck.check(subdomain, prefix, validation_key):
            validation_method = "DCV"
    return validation_method

def delete_domain(domain):
    current_app.logger.info('delete: {}'.format(domain))
    # Delete from Solr
    delete_domain_from_solr(domain)
    # Delete from database
    delete_domain_from_database(domain)

def delete_domain_from_solr(domain):
    # Delete from Solr
    solrurl = config.SOLR_URL
    solrquery = solrurl + searchmysite.solr.solr_delete_query
    data = searchmysite.solr.solr_delete_data.format(domain)
    requests.post(url=solrquery, data=data.encode("utf8"), headers=searchmysite.solr.solr_delete_headers)
    return

def delete_domain_from_database(domain):
    # Delete from database
    conn = get_db()
    cursor = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
    cursor.execute(searchmysite.sql.sql_delete_domain, (domain, domain, domain, domain, domain,))
    conn.commit()
    return

# reply_to_email and to_email optional.
# If reply_to_email None no Reply-To header set, and if to_email None then smtp_to_email env variable is used
# IMPORTANT: This function is in both indexing/common/utils.py and web/content/dynamic/searchmysite/adminutils.py
# so if it is updated in one it should be updated in the other
def send_email(reply_to_email, to_email, subject, text): 
    logger = logging.getLogger()
    success = True
    server = None
    if not to_email:
        recipients = [smtp_to_email]
    else:
        recipients = [to_email, smtp_to_email]
    context = ssl.create_default_context()
    try:
        message = MIMEMultipart()
        message["From"] = smtp_from_email
        message["To"] = recipients[0]
        if reply_to_email:
            message['Reply-To'] = reply_to_email
        message["CC"] = smtp_to_email # Always cc the smtp_to_email env variable
        message["Subject"] = subject
        message.attach(MIMEText(text, "plain"))
        server = smtplib.SMTP_SSL(smtp_server, smtp_port, context=context)
        #server.set_debuglevel(1)
        server.login(smtp_from_email, smtp_from_password)
        server.sendmail(smtp_from_email, recipients, message.as_string())
    except Exception as e:
        success = False
        logger.error('Error sending email: {}'.format(e))
    finally:
        if server is not None:
            server.quit() 
    return success

# This will insert a new full subscription, 
# either starting now if there aren't any subscriptions at all or if there are only past (expired) subscriptions
# or starting when the last subscription ends if there is a current subscription and/or future subscriptions which haven't yet started 
def insert_subscription(domain, tier):
    if tier == 3: # Only get the payment details where there is payment, i.e. if tier == 3
        session_id = request.args.get('session_id')
        stripe.api_key = current_app.config['STRIPE_SECRET_KEY']
        session = stripe.checkout.Session.retrieve(session_id)
        payment_intent = session.to_dict().get('payment_intent')
        current_app.logger.debug('session_id {}, payment_intent: {}'.format(session_id, payment_intent))
    conn = get_db()
    cursor = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
    if tier == 2:
        cursor.execute(searchmysite.sql.sql_update_free_listing_startandend, (tier, domain, tier))
    if tier == 3:
        cursor.execute(searchmysite.sql.sql_insert_full_subscription, (domain, tier, domain, domain, tier, tier, payment_intent))
        cursor.execute(searchmysite.sql.sql_update_full_listing_startandend, (domain, domain, tier))
    conn.commit()
