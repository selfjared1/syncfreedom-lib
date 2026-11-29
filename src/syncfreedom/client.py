"""python-quickbooks for QuickBooks Online companies connected on SyncFreedom.com.

Every QuickBooks request goes to SyncFreedom's proxy, https://syncfreedom.com/qbo/v3/company/<realm>/..., which mirrors
Intuit's /v3/company/<realm>/... . SyncFreedom adds Intuit's token on its own server, checks the API key's permissions
and the account's reads, and passes Intuit's answer back unchanged. This package never sees an Intuit token.

Sign-in is by API key only (`sf_live_...`, from API keys in the SyncFreedom dashboard). Its permissions (Read, Create,
Update, Delete) decide what a script may do.
"""

from __future__ import annotations

import codecs
import datetime as dt
import math
import os
import time
from configparser import ConfigParser
from configparser import Error as ConfigParserError
from decimal import Decimal
from email.utils import parsedate_to_datetime
from urllib.parse import unquote, urlsplit

import requests
from requests.auth import AuthBase
from quickbooks.client import QuickBooks

from . import __version__
from .exceptions import (
    AmbiguousCompanyError,
    AuthenticationError,
    BadRequestError,
    BudgetReachedError,
    CompanyNotFoundError,
    InsufficientCreditsError,
    IntuitUnavailableError,
    NeedsReauthorizationError,
    PermissionDeniedError,
    RateLimitedError,
    RegulatedIndustryError,
    RequestTooLargeError,
    ServerBusyError,
    SubscriptionInactiveError,
    SyncFreedomError,
)

# The SyncFreedom server. Change it with base_url=, the SYNCFREEDOM_URL environment variable, or by setting this.
sync_freedom_url = "https://syncfreedom.com"

CONNECT_TIMEOUT = 10  # seconds to reach SyncFreedom, so a dead network fails fast
DEFAULT_TIMEOUT = 30  # seconds to wait for the company list
PROXY_TIMEOUT = 190  # seconds to wait for a QuickBooks answer: SyncFreedom allows a proxied call 180 s (slow reports)
USER_AGENT = "syncfreedom-python/{0}".format(__version__)
CONFIG_SECTION = "SYNCFREEDOM_CREDENTIALS"
PROXY_PATH = "/qbo/v3"
API_KEYS_PATH = "/app/keys/"
DEFAULT_RETRIES = 3  # extra tries for reads when SyncFreedom or Intuit is briefly unavailable
RETRY_STATUSES = (502, 503, 504)
MAX_RETRY_WAIT = 120  # seconds
ERROR_HEADER = "X-SyncFreedom-Error"  # marks SyncFreedom's own refusals, as opposed to Intuit's answers
_sleep = time.sleep

# SyncFreedom's refusals carry {"error": <code>, "message": ...}. 402 and 403 each have several meanings, so the code
# decides the exception; the status is the fallback for codes this version does not know.
_ERROR_CODES = {
    "bad_request": BadRequestError,
    "method_not_allowed": BadRequestError,
    "unsupported_media_type": BadRequestError,
    "unauthorized": AuthenticationError,
    "subscription_inactive": SubscriptionInactiveError,
    "insufficient_credits": InsufficientCreditsError,
    "budget_reached": BudgetReachedError,
    "insufficient_scope": PermissionDeniedError,
    "regulated_industry": RegulatedIndustryError,
    "not_found": CompanyNotFoundError,
    "needs_reauth": NeedsReauthorizationError,
    "too_large": RequestTooLargeError,
    "rate_limited": RateLimitedError,
    "intuit_unavailable": IntuitUnavailableError,
    "busy": ServerBusyError,
    "server_error": SyncFreedomError,  # SyncFreedom's own fault; a write may have been saved, so never retried
}
_ERRORS = {
    400: BadRequestError,
    401: AuthenticationError,
    402: SubscriptionInactiveError,
    403: PermissionDeniedError,
    404: CompanyNotFoundError,
    405: BadRequestError,
    409: NeedsReauthorizationError,
    413: RequestTooLargeError,
    415: BadRequestError,
    429: RateLimitedError,
    502: IntuitUnavailableError,
    503: IntuitUnavailableError,
    504: IntuitUnavailableError,
}

_NO_TOKENS = ("SyncFreedom no longer hands out QuickBooks tokens (syncfreedom 2.0): it adds Intuit's token on its own "
              "server. Use SyncFreedomQuickBooks(company_id=...) or SyncFreedomQuickBooks.from_connection(connection), "
              "which send every request through SyncFreedom.")
_REMOVED_NAMES = {
    "SyncFreedomAuthClient": _NO_TOKENS,
    "SyncFreedomOAuth2Session": _NO_TOKENS,
    "Environments": "Environments was removed in syncfreedom 2.0: SyncFreedom chooses production or sandbox on its "
                    "server. See the connection's .sandbox.",
}


def __getattr__(name):
    """`from syncfreedom.client import SyncFreedomAuthClient` and the like say what replaced them."""
    if name in _REMOVED_NAMES:
        raise ImportError(_REMOVED_NAMES[name])
    raise AttributeError("module {0!r} has no attribute {1!r}".format(__name__, name))


def _removed_attribute(obj, name, removed):
    """The error for an attribute that 2.0 removed (with its replacement), or the usual one."""
    if name in removed:
        return AttributeError("{0}.{1}: {2}".format(type(obj).__name__, name, removed[name]))
    return AttributeError("{0!r} object has no attribute {1!r}".format(type(obj).__name__, name))


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _retry_after(value):
    """Seconds to wait from a Retry-After header: delay-seconds or an HTTP date (RFC 9110, section 10.2.3)."""
    if value is None:
        return None
    value = str(value).strip()
    try:
        return max(0, int(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    return max(0, math.ceil((when - _now()).total_seconds()))


def _setting(credentials, key):
    """credentials[key] for a dict or a ConfigParser section, with blanks as None."""
    if credentials is None:
        return None
    value = credentials.get(key)
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _mills(value):
    """credit_balance_mills as an int (thousandths of a dollar), or None. The display string is never parsed."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


SAVE_AS_UTF8 = "its text encoding could not be read; save it as UTF-8"
# UTF-32 first: its little-endian mark begins with UTF-16's.
_CONFIG_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),  # what PowerShell 5.1's > and Out-File write
    (codecs.BOM_UTF16_BE, "utf-16"),
)


def _decode_config(raw):
    """A config file's text: UTF-16 or UTF-32 when it starts with that byte-order mark, else UTF-8 with or without
    one (Notepad, PowerShell 5.1's Set-Content -Encoding utf8)."""
    for bom, encoding in _CONFIG_BOMS:
        if raw.startswith(bom):
            return raw.decode(encoding)
    return raw.decode("utf-8-sig")


def _mentions_config_section(raw):
    """Whether a file's bytes name our section, in whatever encoding. The name is ASCII, and dropping NUL bytes turns
    UTF-16 or UTF-32 text (with or without a byte-order mark) into the same ASCII letters."""
    return CONFIG_SECTION.lower().encode("ascii") in raw.replace(b"\x00", b"").lower()


def _config_problem(exc):
    """What is wrong with a config file, by error type and line number only: never the file's text."""
    if isinstance(exc, UnicodeError):
        return SAVE_AS_UTF8
    lineno = getattr(exc, "lineno", None)
    errors = getattr(exc, "errors", None)
    if lineno is None and errors:
        lineno = errors[0][0]
    if lineno is None:
        return type(exc).__name__
    return "{0} on line {1}".format(type(exc).__name__, lineno)


def _read_config(path, required):
    """The [SYNCFREEDOM_CREDENTIALS] section of an ini file as a dict, or None when `required` is False and the file
    or section is missing.

    A file that is found but cannot be used is skipped only when it is clearly some other program's: it never names
    our section. Anything else is an error, because falling through to the next file could sign in to a different
    account. Errors name the file, the problem and a line number, never the file's text (it may hold a key), and are
    raised outside any except block so no parser error carrying that text is chained on.
    """
    path = os.fspath(path)
    if not os.path.isfile(path):
        if required:
            raise ValueError("Could not read the config file {0}: it does not exist.".format(path))
        return None
    problem = None
    try:
        with open(path, "rb") as config_file:
            raw = config_file.read()
    except OSError as exc:
        problem = "it could not be opened ({0})".format(type(exc).__name__)
        raw = None
    if raw is not None:
        # interpolation=None: a value may contain %. The default_section no file can name keeps a [DEFAULT] section
        # (some other tool's settings) from being merged into ours as base_url and so on.
        parser = ConfigParser(interpolation=None, default_section="\x00no default section")
        try:
            text = _decode_config(raw)
            if "\x00" in text:  # UTF-16 or UTF-32 without a byte-order mark
                problem = SAVE_AS_UTF8
            else:
                parser.read_string(text, source=path)
        except (ConfigParserError, UnicodeError) as exc:
            problem = _config_problem(exc)
    # An unopenable file cannot be shown to be someone else's, so it counts as ours.
    ours = raw is None or _mentions_config_section(raw)
    if problem is not None:
        if required or ours:
            raise ValueError("Could not read the config file {0}: {1}. Fix or remove the file.".format(path, problem))
        return None
    if not parser.has_section(CONFIG_SECTION):
        if required:
            raise ValueError("{0} has no [{1}] section.".format(path, CONFIG_SECTION))
        if ours:  # e.g. [syncfreedom_credentials] or [ SYNCFREEDOM_CREDENTIALS ]: section names are exact
            raise ValueError("{0} mentions {1} but has no section named exactly [{1}]. Fix the section header or "
                             "remove the file.".format(path, CONFIG_SECTION))
        return None
    return dict(parser[CONFIG_SECTION])


def config_file_paths():
    """Where the package looks for a config file when no sign-in is passed: SYNCFREEDOM_CONFIG if set, otherwise
    config.ini in the working folder, then .syncfreedom.ini in the home folder."""
    explicit = os.environ.get("SYNCFREEDOM_CONFIG")
    if explicit:
        return [explicit]
    return [os.path.join(os.getcwd(), "config.ini"), os.path.join(os.path.expanduser("~"), ".syncfreedom.ini")]


def _find_credentials():
    """The sign-in to use when none is passed, and where it came from. The first place that has one wins, even a
    password-only one (which then fails), so a later file can never switch accounts."""
    api_key = (os.environ.get("SYNCFREEDOM_API_KEY") or "").strip()
    if api_key:
        return {"api_key": api_key}, "SYNCFREEDOM_API_KEY"
    username = (os.environ.get("SYNCFREEDOM_USERNAME") or "").strip()
    password = os.environ.get("SYNCFREEDOM_PASSWORD")
    if username and password is not None:
        source = "the SYNCFREEDOM_USERNAME and SYNCFREEDOM_PASSWORD environment variables"
        return {"username": username, "password": password}, source
    explicit = bool(os.environ.get("SYNCFREEDOM_CONFIG"))
    for path in config_file_paths():
        section = _read_config(path, required=explicit)
        if section is not None:
            return section, path
    return None, None


def _password_sign_in_ended(source, base_url):
    """The error for a username and password with no API key. It never repeats either value."""
    where = "" if source in (None, "argument") else " (found in {0})".format(source)
    return ValueError(
        "Password sign-in ended in syncfreedom 2.0{0}: SyncFreedom now needs an API key. Create one in the SyncFreedom "
        "dashboard under API keys ({1}{2}) with the permissions your script needs, then use api_key = sf_live_... "
        "instead of username and password.".format(where, base_url, API_KEYS_PATH))


def _missing_permissions(body):
    """The permissions a 403 insufficient_scope lists as missing, e.g. ["qbo:create"], from its missing_permissions
    field (the message is for people and is not parsed)."""
    value = body.get("missing_permissions")
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


_API_REMOVED = {
    "get_token": _NO_TOKENS,
    "uses_api_key": "removed in syncfreedom 2.0: every SyncFreedomAPI signs in with an API key.",
}


class _BearerKey(AuthBase):
    """Sets the API key on each request. Passed as the request's own auth, so requests uses it instead of a netrc
    entry or a session.auth for the same host (both of which would replace a plain Authorization header)."""

    def __init__(self, authorization):
        self._authorization = authorization

    def __call__(self, request):
        request.headers["Authorization"] = self._authorization
        return request

    def __repr__(self):
        return "<_BearerKey>"  # never the key


def _normalized_url(url):
    """The URL exactly as requests will send it: host lowercased, dot segments removed, unreserved characters decoded."""
    prepared = requests.PreparedRequest()
    prepared.prepare_url(url, None)
    return prepared.url


def _has_traversal(path):
    """Whether a path has a "." or ".." segment or a backslash, in any percent-encoding: a server could resolve one
    to a path outside the proxy after the prefix check passed."""
    for _ in range(5):  # %252e%252e and deeper
        decoded = unquote(path)
        if decoded == path:
            break
        path = decoded
    return "\\" in path or any(segment in (".", "..") for segment in path.split("/"))


class SyncFreedomAPI(object):
    """The calls this package makes to SyncFreedom.com, signed in with an API key.

    Pass `api_key`, or `credentials` holding 'api_key' (a dict, a ConfigParser section, or the path of an ini file with
    a [SYNCFREEDOM_CREDENTIALS] section). With neither, the key is found in this order: SYNCFREEDOM_API_KEY; the file
    named by SYNCFREEDOM_CONFIG, or else config.ini in the working folder, then ~/.syncfreedom.ini.

    A username and password found where the key should be raise an error: password sign-in ended in 2.0.

    Reads (GET requests and queries) that fail because SyncFreedom or Intuit is briefly unavailable are tried again up
    to `retries` times, waiting as long as the server's Retry-After asks. Writes and batches are never retried, because
    they could run twice; pass request_id= to python-quickbooks for writes you retry yourself. An attachment upload is
    retried only when SyncFreedom answers `busy`, which it does before anything reaches QuickBooks.
    """

    def __init__(self, credentials=None, api_key=None, base_url=None, timeout=None, session=None,
                 retries=DEFAULT_RETRIES):
        self.credentials_source = "argument"
        if isinstance(credentials, (str, os.PathLike)):
            self.credentials_source = os.fspath(credentials)
            credentials = _read_config(credentials, required=True)
        api_key = (api_key or "").strip() or None
        if api_key is None and credentials is None:
            credentials, self.credentials_source = _find_credentials()
        self.base_url = (base_url or os.environ.get("SYNCFREEDOM_URL") or _setting(credentials, "base_url")
                         or sync_freedom_url).rstrip("/")
        api_key = api_key or _setting(credentials, "api_key")
        if not api_key:
            if credentials is not None and (_setting(credentials, "username") or credentials.get("password")):
                raise _password_sign_in_ended(self.credentials_source, self.base_url)
            if credentials is not None:
                raise ValueError("credentials need 'api_key': a SyncFreedom API key (sf_live_...).")
            raise ValueError("No SyncFreedom API key found. Pass api_key=, set SYNCFREEDOM_API_KEY, or add a [{0}] "
                             "section with api_key to one of: {1}.".format(CONFIG_SECTION,
                                                                           ", ".join(config_file_paths())))
        self._authorization = "Bearer " + api_key
        self._auth = _BearerKey(self._authorization)
        self.timeout = timeout
        self.retries = retries
        self.session = session or requests.Session()

    def __repr__(self):
        return "<SyncFreedomAPI {0}>".format(self.base_url)

    @property
    def proxy_url(self):
        """Where python-quickbooks sends its requests: <SyncFreedom>/qbo/v3."""
        return self.base_url + PROXY_PATH

    def _send(self, method, url, headers, *, params=None, data=None, timeout, retry, retry_intuit_429=False,
              retry_busy=False, allow_redirects=True):
        """One request, tried again (when `retry`) on 502, 503 and 504, a dropped connection or a timeout, and on
        Intuit's 429 when `retry_intuit_429`. With `retry_busy` alone, only SyncFreedom's `busy` refusal is tried
        again: it is given before anything reaches QuickBooks."""
        attempt = 0
        while True:
            try:
                response = self.session.request(method, url, headers=headers, params=params, data=data,
                                                auth=self._auth, timeout=timeout, allow_redirects=allow_redirects)
            except (requests.ConnectionError, requests.Timeout) as exc:
                # A certificate or proxy problem will not fix itself in a few seconds.
                permanent = isinstance(exc, (requests.exceptions.SSLError, requests.exceptions.ProxyError))
                if not retry or permanent or attempt >= self.retries:
                    raise
                _sleep(self._wait(attempt, None))
                attempt += 1
                continue
            if response.is_redirect:
                # Never followed: the key and a POST body must not go wherever a redirect points.
                raise self._redirect_error(response)
            retryable = retry and (response.status_code in RETRY_STATUSES or (
                retry_intuit_429 and response.status_code == 429 and not self.is_refusal(response)))
            retryable = retryable or (retry_busy and self._refusal_code(response) == "busy")
            if retryable and attempt < self.retries:
                _sleep(self._wait(attempt, _retry_after(response.headers.get("Retry-After"))))
                attempt += 1
                continue
            return response

    def _redirect_error(self, response):
        target = urlsplit(requests.compat.urljoin(response.url or self.base_url, response.headers.get("Location", "")))
        where = "{0}://{1}".format(target.scheme, target.netloc) if target.netloc else "another address"
        return SyncFreedomError("{0} redirected this request to {1}. Requests are never followed to another address; "
                                "set base_url (or SYNCFREEDOM_URL) to the server's address.".format(self.base_url,
                                                                                                    where),
                                response.status_code)

    def _timeout(self, read_timeout):
        """A user's timeout= applies to both connecting and reading; otherwise connect fast and wait long enough to
        read."""
        return self.timeout if self.timeout is not None else (CONNECT_TIMEOUT, read_timeout)

    def __getattr__(self, name):
        raise _removed_attribute(self, name, _API_REMOVED)

    @staticmethod
    def _wait(attempt, retry_after):
        """Seconds before the next try: the server's Retry-After, else 2, 4, 8... seconds."""
        seconds = retry_after if retry_after is not None else 2 ** (attempt + 1)
        return max(0, min(seconds, MAX_RETRY_WAIT))

    @staticmethod
    def is_refusal(response):
        """Whether a response is SyncFreedom's own refusal rather than Intuit's answer."""
        return response.headers.get(ERROR_HEADER, "").strip() == "1"

    @staticmethod
    def _body(response):
        """A refusal's JSON object, or {}."""
        try:
            body = response.json()
        except ValueError:
            body = None
        return body if isinstance(body, dict) else {}

    @classmethod
    def _refusal_code(cls, response):
        """SyncFreedom's error code when the response is one of its refusals, else None."""
        if not cls.is_refusal(response):
            return None
        code = cls._body(response).get("error")
        return code if isinstance(code, str) else None

    @classmethod
    def error_for(cls, response):
        """The SyncFreedomError for a refusal, chosen by SyncFreedom's error code (402 and 403 each have several
        meanings), else by the HTTP status."""
        body = cls._body(response)
        code = body.get("error") if isinstance(body.get("error"), str) else None
        detail = body.get("message") or body.get("detail") or (response.text or "")[:500] or response.reason or ""
        error_class = _ERROR_CODES.get(code) or _ERRORS.get(response.status_code, SyncFreedomError)
        retry_after = _retry_after(response.headers.get("Retry-After"))
        if error_class is PermissionDeniedError:
            return PermissionDeniedError(detail, response.status_code, retry_after, code,
                                         missing_permissions=_missing_permissions(body))
        return error_class(detail, response.status_code, retry_after, code)

    def _headers(self, extra=None):
        headers = {name: value for name, value in (extra or {}).items() if name.lower() != "authorization"}
        headers["User-Agent"] = USER_AGENT
        headers.setdefault("Accept", "application/json")  # the key is added by self._auth
        return headers

    def _get_json(self, url):
        response = self._send("GET", url, self._headers(), timeout=self._timeout(DEFAULT_TIMEOUT), retry=True,
                              allow_redirects=False)
        if response.status_code != 200:
            raise self.error_for(response)
        try:
            return response.json()
        except ValueError:
            raise SyncFreedomError("SyncFreedom sent a response that is not JSON.", response.status_code) from None

    def company_list(self):
        """GET /api/v1/qbo/companies/: (connection records, the account's credit balance in mills or None)."""
        body = self._get_json(self.base_url + "/api/v1/qbo/companies/")
        if not isinstance(body, dict):
            raise SyncFreedomError("SyncFreedom sent a company list that is not a JSON object.", 200)
        companies = body.get("companies") or []
        if not isinstance(companies, list) or not all(isinstance(c, dict) and "realm_id" in c for c in companies):
            raise SyncFreedomError("SyncFreedom sent a company list in an unexpected shape.", 200)
        records = [_record_from_company(company) for company in companies]
        return records, _mills(body.get("credit_balance_mills"))

    def list_companies(self):
        """Every company connected under this account, as connection records."""
        return self.company_list()[0]

    def _check_proxy_url(self, url):
        """The URL to send, as requests will send it, after refusing (before anything is sent) any URL that is not
        under this server's proxy: the API key goes nowhere else. Checks the normalized URL, so ../ cannot climb out
        after the check, and refuses dot segments in any encoding, which requests decodes but leaves in place."""
        normalized = _normalized_url(url)
        parts, base = urlsplit(normalized), urlsplit(_normalized_url(self.proxy_url + "/"))
        allowed = ((parts.scheme, parts.netloc) == (base.scheme, base.netloc) and parts.path.startswith(base.path)
                   and not _has_traversal(urlsplit(url).path) and not _has_traversal(parts.path))
        if not allowed:
            raise ValueError("Refusing to send the SyncFreedom API key to {0}://{1}{2}: only paths under {3}/ are "
                             "allowed.".format(parts.scheme, parts.netloc, parts.path, self.proxy_url))
        return normalized, parts.path

    @staticmethod
    def is_read(method, path):
        """GET requests and queries only read. Everything else (writes, batch, send, upload) could change the books,
        so it is never retried."""
        method = method.upper()
        return method == "GET" or (method == "POST" and path.rstrip("/").lower().endswith("/query"))

    @staticmethod
    def is_upload(method, path):
        """An attachment upload (POST upload). It is retried only when SyncFreedom refused it as `busy`, which happens
        before it reaches QuickBooks."""
        return method.upper() == "POST" and path.rstrip("/").lower().endswith("/upload")

    def proxy_request(self, method, url, headers=None, params=None, data=None):
        """Send one QuickBooks request through SyncFreedom's proxy and return Intuit's response unchanged.

        SyncFreedom's own refusals (marked X-SyncFreedom-Error: 1) raise the matching SyncFreedomError instead.
        """
        url, path = self._check_proxy_url(url)
        response = self._send(method, url, self._headers(headers), params=params, data=data,
                              timeout=self._timeout(PROXY_TIMEOUT), retry=self.is_read(method, path),
                              retry_intuit_429=True, retry_busy=self.is_read(method, path) or self.is_upload(method, path),
                              allow_redirects=False)
        if self.is_refusal(response):
            raise self.error_for(response)
        return response


def _record_from_company(company):
    """A connection record from one entry of the company list."""
    return {
        "realm_id": str(company["realm_id"]),
        "qbo_company_name": company.get("name"),
        "status": company.get("status"),
        "sandbox": company.get("sandbox"),
        "reads_this_month": company.get("reads_this_month"),
        "included_left": company.get("included_left"),
        "paid_reads_this_month": company.get("paid_reads_this_month"),
        "monthly_budget_cents": company.get("monthly_budget_cents"),
    }


_CONNECTION_REMOVED = dict.fromkeys(
    ("access_token", "refresh_token", "expires_at", "access_token_expires_in_seconds",
     "x_refresh_token_expires_in_seconds", "last_refresh_dt", "renew", "needs_renewal", "can_renew"), _NO_TOKENS)
_CONNECTION_REMOVED.update(dict.fromkeys(
    ("base_url", "minorversion"),
    "removed in syncfreedom 2.0: SyncFreedom chooses the environment on its server (see .sandbox) and the minor "
    "version unless you pass minorversion= to SyncFreedomQuickBooks."))


class SyncFreedomQBOConnection(object):
    """One QuickBooks Online company connected on SyncFreedom.com, as the company list shows it.

    SyncFreedomQBOConnection("4620816365170156840")                    # API key found on its own
    SyncFreedomQBOConnection("4620816365170156840", api_key="sf_live_...")

    Attributes: realm_id (also company_id), qbo_company_name, status ("connected" or "needs_reauth"), sandbox, this
    calendar month's usage: reads_this_month, included_left (included reads left) and paid_reads_this_month (reads paid
    from credits), and monthly_budget_cents (the company's monthly budget in cents, or None).
    """

    _FIELDS = ("qbo_company_name", "status", "sandbox", "reads_this_month", "included_left", "paid_reads_this_month",
               "monthly_budget_cents")

    def __init__(self, company_id, credentials=None, qbo_connection_dict=None, *, api_key=None, base_url=None,
                 timeout=None, retries=DEFAULT_RETRIES, api=None):
        if qbo_connection_dict is not None:
            raise TypeError("qbo_connection_dict was removed in syncfreedom 2.0. " + _NO_TOKENS)
        api = api or SyncFreedomAPI(credentials, api_key=api_key, base_url=base_url, timeout=timeout, retries=retries)
        connections = SyncFreedomQBOConnections(api=api)
        found = connections.get_from_realm_id(company_id)
        self._load(found.realm_id, {field: getattr(found, field) for field in self._FIELDS}, api)
        self.credentials = credentials

    @classmethod
    def _from_record(cls, record, api):
        connection = cls.__new__(cls)
        connection._load(record["realm_id"], record, api)
        return connection

    def _load(self, realm_id, record, api):
        self.realm_id = str(realm_id)
        self.credentials = None  # as in 1.x: only a connection built from its own credentials holds them
        for field in self._FIELDS:
            setattr(self, field, record.get(field))
        self._api = api

    def __getattr__(self, name):
        raise _removed_attribute(self, name, _CONNECTION_REMOVED)

    def __repr__(self):
        return "<SyncFreedomQBOConnection realm_id={0!r} company={1!r} status={2!r}>".format(
            self.realm_id, self.qbo_company_name, self.status)

    @property
    def company_id(self):
        return self.realm_id


class SyncFreedomQBOConnections(object):
    """Every QuickBooks Online company connected under one SyncFreedom account.

    SyncFreedomQBOConnections()                        # API key found on its own
    SyncFreedomQBOConnections(api_key="sf_live_...")

    `credit_balance` is the account's prepaid credit in dollars, as a Decimal (it can be slightly below zero), and
    `credit_balance_mills` the same amount as an int in thousandths of a dollar. Both are None if SyncFreedom did not
    send it.
    """

    def __init__(self, credentials=None, *, api_key=None, base_url=None, timeout=None, retries=DEFAULT_RETRIES,
                 api=None):
        self.credentials = credentials
        self._api = api or SyncFreedomAPI(credentials, api_key=api_key, base_url=base_url, timeout=timeout,
                                          retries=retries)
        records, self.credit_balance_mills = self._api.company_list()
        self.credit_balance = None if self.credit_balance_mills is None else Decimal(self.credit_balance_mills) / 1000
        self.qbo_connections = [SyncFreedomQBOConnection._from_record(record, self._api) for record in records]

    def __iter__(self):
        return iter(self.qbo_connections)

    def __len__(self):
        return len(self.qbo_connections)

    def __repr__(self):
        return "<SyncFreedomQBOConnections {0} companies>".format(len(self.qbo_connections))

    @property
    def company_name_list(self):
        return [qbo_connection.qbo_company_name for qbo_connection in self.qbo_connections]

    def _reconnect_hint(self):
        return "If it was connected before, it may need reconnecting at {0}/app/companies/".format(self._api.base_url)

    def get_from_company_name(self, company_name):
        """The company with this name, ignoring case. Raises AmbiguousCompanyError if two share it, so a write cannot
        go to the wrong books. Names can change; the realm id cannot, so prefer get_from_realm_id in scripts."""
        wanted = company_name.strip().lower()
        matches = [c for c in self.qbo_connections if (c.qbo_company_name or "").strip().lower() == wanted]
        if len(matches) > 1:
            raise AmbiguousCompanyError('{0} companies are named "{1}" (realm IDs {2}). Pass company_id instead.'.format(
                len(matches), company_name, ", ".join(c.realm_id for c in matches)))
        if not matches:
            raise CompanyNotFoundError("No connected company is named {0!r}. {1}".format(
                company_name, self._reconnect_hint()))
        return matches[0]

    get_by_company_name = get_from_company_name  # the name 1.0's README used

    def get_from_realm_id(self, realm_id):
        for qbo_connection in self.qbo_connections:
            if qbo_connection.realm_id == str(realm_id):
                return qbo_connection
        raise CompanyNotFoundError("No connected company has realm id {0!r}. {1}".format(
            realm_id, self._reconnect_hint()))


def _choose_connection(company_name, api):
    """The company by name, else the account's only connected company."""
    connections = SyncFreedomQBOConnections(api=api)
    if company_name is not None:
        return connections.get_from_company_name(company_name)
    connected = [c for c in connections if c.status in (None, "connected")]
    if len(connected) == 1:
        return connected[0]
    if not connected:
        raise CompanyNotFoundError("No companies are connected under this SyncFreedom account. {0}".format(
            connections._reconnect_hint()))
    raise ValueError("This SyncFreedom account has {0} connected companies; pass company_id (the realm id from the "
                     "Companies page). Companies: {1}".format(len(connected), ", ".join(
                         "{0!r} ({1})".format(c.qbo_company_name, c.realm_id) for c in connected)))


_QUICKBOOKS_REMOVED = {
    "renew_token": _NO_TOKENS,
    "refresh_token": _NO_TOKENS,
}


class SyncFreedomQuickBooks(QuickBooks):
    """python-quickbooks' QuickBooks client for a company connected on SyncFreedom.com.

    SyncFreedomQuickBooks(company_id="4620816365170156840")  # the realm id from the Companies page; API key found
    SyncFreedomQuickBooks(company_id="4620816365170156840", api_key="sf_live_...")
    SyncFreedomQuickBooks(company_name="Acme Hardware")       # convenient, but names can change and can be shared
    SyncFreedomQuickBooks()                                   # the account's only connected company
    SyncFreedomQuickBooks.from_connection(connection)        # a company from SyncFreedomQBOConnections

    Every request goes through SyncFreedom's proxy, which adds Intuit's token, checks the key's permissions and the
    account's reads, and returns Intuit's answer unchanged. With company_id, nothing is sent until the first request.
    """

    def __new__(cls, company_id=None, credentials=None, sandbox=None, *, company_name=None, api_key=None,
                base_url=None, timeout=None, retries=None, api=None, connection=None, **kwargs):
        if sandbox is not None:
            raise TypeError("sandbox= was removed in syncfreedom 2.0: SyncFreedom chooses production or sandbox on "
                            "its server. Remove the argument.")
        for name in ("auth_client", "refresh_token"):
            if name in kwargs:
                raise TypeError("{0}= was removed in syncfreedom 2.0. {1}".format(name, _NO_TOKENS))
        if connection is None:
            api = api or SyncFreedomAPI(credentials, api_key=api_key, base_url=base_url, timeout=timeout,
                                        retries=DEFAULT_RETRIES if retries is None else retries)
            if company_id is None:
                connection = _choose_connection(company_name, api)
        else:
            # The connection already carries its sign-in, server and retry settings; these would silently not apply.
            ignored = [name for name, value in (("credentials", credentials), ("company_name", company_name),
                                                ("api_key", api_key), ("base_url", base_url), ("timeout", timeout),
                                                ("retries", retries), ("api", api)) if value is not None]
            if ignored:
                raise ValueError("{0} cannot be combined with connection=; the connection's own sign-in and settings "
                                 "are used.".format(", ".join(ignored)))
            api = connection._api
        if company_id is not None and connection is not None and str(company_id) != connection.realm_id:
            raise ValueError("company_id {0} does not match the connection's realm id {1}.".format(
                company_id, connection.realm_id))

        instance = object.__new__(cls)
        instance.company_id = str(company_id) if company_id is not None else connection.realm_id
        instance.api = api
        instance._connection = connection
        instance.session = api.session  # proxies, certificates or adapters set on it apply to every request
        instance.sandbox = connection.sandbox if connection is not None else None
        instance.minorversion = kwargs.get("minorversion")  # None: SyncFreedom chooses
        instance.invoice_link = kwargs.get("invoice_link", False)
        if "verifier_token" in kwargs:
            instance.verifier_token = kwargs.get("verifier_token")
        if "use_decimal" in kwargs:
            instance.use_decimal = kwargs.get("use_decimal")
        return instance

    def __getattr__(self, name):
        raise _removed_attribute(self, name, _QUICKBOOKS_REMOVED)

    @classmethod
    def from_connection(cls, connection, **kwargs):
        """A client for a company from SyncFreedomQBOConnections, reusing its sign-in."""
        return cls(connection=connection, **kwargs)

    @property
    def connection(self):
        """This company as the company list shows it (status, sandbox, usage). Fetched on first use."""
        if self._connection is None:
            self._connection = SyncFreedomQBOConnections(api=self.api).get_from_realm_id(self.company_id)
        return self._connection

    @property
    def api_url(self):
        return self.api.proxy_url

    def process_request(self, request_type, url, headers="", params="", data=""):
        """Every python-quickbooks request (make_request, download_pdf, uploads, send) comes through here."""
        return self.api.proxy_request(request_type, url, headers=headers or None, params=params or None,
                                      data=data or None)

    def get_current_user(self):
        raise NotImplementedError("get_current_user() reads Intuit's appcenter, which SyncFreedom's proxy does not "
                                  "reach. Use SyncFreedomQBOConnections() for the companies under this account.")
