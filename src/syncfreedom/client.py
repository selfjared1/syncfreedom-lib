"""SyncFreedom.com as the OAuth layer for python-quickbooks.

SyncFreedom holds each company's Intuit refresh token and refreshes it itself. This package asks SyncFreedom for a
current access token and hands it to python-quickbooks. SyncFreedomQuickBooks asks again whenever its token has less
than RENEW_MARGIN left, so long jobs keep working.

Two ways to sign in:
- An API key (`sf_live_...`, created under API keys in the SyncFreedom dashboard with "Allow writes" checked). Preferred:
  it can be revoked on its own, is not subject to the wrong-password limit, and SyncFreedom also says which QuickBooks
  environment and minor version to use.
- The SyncFreedom email and password, over HTTP Basic auth. This is what 1.0 used, and it still works.
"""

from __future__ import annotations

import codecs
import datetime as dt
import math
import os
import time
import warnings
from base64 import b64encode
from configparser import ConfigParser
from configparser import Error as ConfigParserError
from email.utils import parsedate_to_datetime
from urllib.parse import quote, urljoin, urlsplit

import requests
from intuitlib.client import AuthClient
from intuitlib.utils import get_discovery_doc, send_request
from quickbooks.client import QuickBooks
from requests_oauthlib import OAuth2Session

from . import __version__
from .exceptions import (
    AmbiguousCompanyError,
    AuthenticationError,
    CompanyNotFoundError,
    IntuitUnavailableError,
    NeedsReauthorizationError,
    PermissionDeniedError,
    RateLimitedError,
    SubscriptionInactiveError,
    SyncFreedomError,
)
from .session import SyncFreedomOAuth2Session

# The SyncFreedom server. Change it with base_url=, the SYNCFREEDOM_URL environment variable, or by setting this.
sync_freedom_url = "https://syncfreedom.com"

DEFAULT_TIMEOUT = 30  # seconds, for each request to SyncFreedom
RENEW_MARGIN = dt.timedelta(minutes=5)  # get a new access token when the current one has less than this left
DEFAULT_MINOR_VERSION = getattr(QuickBooks, "MINIMUM_MINOR_VERSION", 75)
USER_AGENT = "syncfreedom-python/{0}".format(__version__)
MAX_PAGES = 1000
CONFIG_SECTION = "SYNCFREEDOM_CREDENTIALS"
DEFAULT_RETRIES = 3  # extra tries when SyncFreedom or Intuit is briefly unavailable
RETRY_STATUSES = (502, 503, 504)
MAX_RETRY_WAIT = 120  # seconds
_sleep = time.sleep

_ERRORS = {
    401: AuthenticationError,
    402: SubscriptionInactiveError,
    403: PermissionDeniedError,
    404: CompanyNotFoundError,
    409: NeedsReauthorizationError,
    429: RateLimitedError,
    503: IntuitUnavailableError,
}


class Environments(object):
    SANDBOX = "sandbox"
    PRODUCTION = "production"


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _parse_datetime(value):
    """An ISO 8601 time from SyncFreedom as an aware UTC datetime, or None."""
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed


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
    account. Errors name the file, the problem and a line number, never the file's text (it may hold a key or
    password), and are raised outside any except block so no parser error carrying that text is chained on.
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
        # interpolation=None: a password may contain %. The default_section no file can name keeps a [DEFAULT]
        # section (some other tool's settings) from being merged into ours as base_url, password and so on.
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
    """The sign-in to use when none is passed, and where it came from."""
    api_key = (os.environ.get("SYNCFREEDOM_API_KEY") or "").strip()
    if api_key:
        return {"api_key": api_key}, "SYNCFREEDOM_API_KEY"
    username = (os.environ.get("SYNCFREEDOM_USERNAME") or "").strip()
    password = os.environ.get("SYNCFREEDOM_PASSWORD")
    if username and password is not None:
        return {"username": username, "password": password}, "SYNCFREEDOM_USERNAME"
    explicit = bool(os.environ.get("SYNCFREEDOM_CONFIG"))
    for path in config_file_paths():
        section = _read_config(path, required=explicit)
        if section is not None:
            return section, path
    return None, None


class SyncFreedomAPI(object):
    """The calls this package makes to SyncFreedom.com.

    Pass `api_key`, or `credentials` holding 'api_key' or 'username' and 'password' (a dict, a ConfigParser section,
    or the path of an ini file with a [SYNCFREEDOM_CREDENTIALS] section). With neither, the sign-in is found in this
    order: SYNCFREEDOM_API_KEY; SYNCFREEDOM_USERNAME and SYNCFREEDOM_PASSWORD; the file named by SYNCFREEDOM_CONFIG,
    or else config.ini in the working folder, then ~/.syncfreedom.ini.

    Requests that fail because SyncFreedom or Intuit is briefly unavailable (a network error, or HTTP 502, 503 or
    504) are tried again up to `retries` times, waiting as long as the server's Retry-After asks.
    """

    def __init__(self, credentials=None, api_key=None, base_url=None, timeout=DEFAULT_TIMEOUT, session=None,
                 retries=DEFAULT_RETRIES):
        self.credentials_source = "argument"
        if isinstance(credentials, (str, os.PathLike)):
            self.credentials_source = os.fspath(credentials)
            credentials = _read_config(credentials, required=True)
        api_key = (api_key or "").strip() or None
        if api_key is None and credentials is None:
            credentials, self.credentials_source = _find_credentials()
        api_key = api_key or _setting(credentials, "api_key")
        if api_key:
            self._authorization = "Bearer " + api_key
        elif credentials is not None:
            username = _setting(credentials, "username")
            password = credentials.get("password")
            if username is None or password is None:
                raise ValueError("credentials need 'username' (your SyncFreedom email) and 'password', or 'api_key'.")
            raw = "{0}:{1}".format(username, password).encode("utf-8")
            self._authorization = "Basic " + b64encode(raw).decode("ascii")
        else:
            raise ValueError("No SyncFreedom sign-in found. Pass api_key= or credentials=, set SYNCFREEDOM_API_KEY, "
                             "or add a [{0}] section to one of: {1}.".format(CONFIG_SECTION,
                                                                             ", ".join(config_file_paths())))
        self.uses_api_key = bool(api_key)
        self.base_url = (base_url or os.environ.get("SYNCFREEDOM_URL") or _setting(credentials, "base_url")
                         or sync_freedom_url).rstrip("/")
        self.timeout = timeout
        self.retries = retries
        self._http = session or requests.Session()

    def __repr__(self):
        method = "api_key" if self.uses_api_key else "password"
        return "<SyncFreedomAPI {0} ({1})>".format(self.base_url, method)

    def _get(self, url, params=None):
        headers = {"Authorization": self._authorization, "Accept": "application/json", "User-Agent": USER_AGENT}
        attempt = 0
        while True:
            try:
                response = self._http.get(url, params=params, headers=headers, timeout=self.timeout)
            except (requests.ConnectionError, requests.Timeout) as exc:
                # A certificate or proxy problem will not fix itself in a few seconds.
                permanent = isinstance(exc, (requests.exceptions.SSLError, requests.exceptions.ProxyError))
                if permanent or attempt >= self.retries:
                    raise
                _sleep(self._wait(attempt, None))
                attempt += 1
                continue
            if response.status_code in RETRY_STATUSES and attempt < self.retries:
                _sleep(self._wait(attempt, _retry_after(response.headers.get("Retry-After"))))
                attempt += 1
                continue
            break
        if response.status_code != 200:
            raise self._error(response)
        try:
            return response.json()
        except ValueError:
            raise SyncFreedomError("SyncFreedom sent a response that is not JSON.", response.status_code) from None

    @staticmethod
    def _wait(attempt, retry_after):
        """Seconds before the next try: the server's Retry-After, else 2, 4, 8... seconds."""
        seconds = retry_after if retry_after is not None else 2 ** (attempt + 1)
        return max(0, min(seconds, MAX_RETRY_WAIT))

    @staticmethod
    def _error(response):
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            body = {}
        detail = body.get("detail") or body.get("message") or (response.text or "")[:500] or response.reason or ""
        error_class = _ERRORS.get(response.status_code, SyncFreedomError)
        return error_class(detail, response.status_code, _retry_after(response.headers.get("Retry-After")))

    def _on_this_server(self, url, current):
        """A `next` link (absolute or relative to `current`), pointed at the server this client was set up for, so
        credentials go nowhere else."""
        parts = urlsplit(urljoin(current, url))
        origin = urlsplit(self.base_url)
        return "{0}://{1}{2}{3}".format(origin.scheme, origin.netloc, parts.path, "?" + parts.query if parts.query else "")

    def list_companies(self):
        """Every company connected under this account, as connection records.

        With an API key the records have no token yet; SyncFreedomQBOConnection gets one when it is first needed.
        """
        if self.uses_api_key:
            body = self._get(self.base_url + "/api/v1/qbo/companies/")
            return [_record_from_v1_company(company) for company in body.get("companies", [])]

        records = []
        url = self.base_url + "/api/qbo_connections"
        seen = set()
        while url and url not in seen and len(seen) < MAX_PAGES:
            seen.add(url)
            received_at = _now()
            body = self._get(url)
            records.extend(_record_from_legacy(result, received_at) for result in body.get("results", []))
            url = self._on_this_server(body["next"], url) if body.get("next") else None
        if url:
            raise SyncFreedomError("Stopped listing companies after {0} pages: SyncFreedom still pointed at another "
                                   "page ({1}), so the list would be incomplete.".format(len(seen), url))
        return records

    def get_token(self, realm_id):
        """A connection record with a current access token for one company."""
        realm_id = str(realm_id)
        if self.uses_api_key:
            body = self._get(self.base_url + "/api/v1/qbo/companies/{0}/token/".format(quote(realm_id, safe="")))
            return _record_from_v1_token(body)

        received_at = _now()
        body = self._get(self.base_url + "/api/qbo_connection", params={"realm_id": realm_id})
        results = body.get("results", [])
        if not results:
            raise CompanyNotFoundError("Company {0} is not connected under this SyncFreedom account.".format(realm_id))
        if len(results) > 1:
            raise SyncFreedomError("Company {0} returned {1} results.".format(realm_id, len(results)))
        return _record_from_legacy(results[0], received_at)


def _record_from_legacy(result, received_at=None):
    """A record from the 1.0 endpoints' shape. Both expiry counts are measured from when the response was sent."""
    received_at = received_at or _now()
    seconds = result.get("access_token_expires_in_seconds")
    return {
        "realm_id": str(result["realm_id"]) if result.get("realm_id") is not None else None,
        "qbo_company_name": result.get("qbo_company_name"),
        "status": "connected",
        "last_refresh_dt": result.get("last_refreshed_dt"),
        "access_token": result.get("access_token"),
        "access_token_expires_in_seconds": seconds,
        "expires_at": received_at + dt.timedelta(seconds=seconds) if seconds is not None else None,
        "refresh_token": result.get("refresh_token"),
        "x_refresh_token_expires_in_seconds": result.get("x_refresh_token_expires_in_seconds"),
        # Sent by current servers (older ones leave them out); they settle the environment and minor version.
        "base_url": result.get("base_url"),
        "minorversion": result.get("minorversion"),
    }


def _record_from_v1_company(company):
    return {
        "realm_id": str(company["realm_id"]),
        "qbo_company_name": company.get("name"),
        "status": company.get("status"),
    }


def _record_from_v1_token(body):
    now = _now()
    expires_at = _parse_datetime(body.get("expires_at"))
    return {
        "realm_id": str(body["realm_id"]),
        "qbo_company_name": body.get("name"),
        "status": "connected",
        "last_refresh_dt": now.isoformat().replace("+00:00", "Z"),
        "access_token": body.get("access_token"),
        "access_token_expires_in_seconds": int((expires_at - now).total_seconds()) if expires_at else None,
        "expires_at": expires_at,
        # SyncFreedom never hands out Intuit's refresh token; it refreshes every connection itself.
        "refresh_token": None,
        "x_refresh_token_expires_in_seconds": None,
        "base_url": body.get("base_url"),
        "minorversion": body.get("minorversion"),
    }


class SyncFreedomQBOConnection(object):
    """One QuickBooks Online company connected on SyncFreedom.com, with its current access token.

    SyncFreedomQBOConnection("4620816365170156840", credentials)       # email and password
    SyncFreedomQBOConnection("4620816365170156840", api_key="sf_live_...")

    `refresh_token` is not Intuit's refresh token: SyncFreedom keeps that and refreshes the connection itself. Call
    renew() for a new access token; SyncFreedomQuickBooks does this on its own.
    """

    _FIELDS = ("qbo_company_name", "status", "last_refresh_dt", "access_token_expires_in_seconds", "expires_at",
               "refresh_token", "x_refresh_token_expires_in_seconds", "base_url", "minorversion")

    def __init__(self, company_id, credentials=None, qbo_connection_dict=None, *, api_key=None, base_url=None,
                 timeout=DEFAULT_TIMEOUT, retries=DEFAULT_RETRIES, api=None):
        self.realm_id = str(company_id)
        self.credentials = credentials
        for field in self._FIELDS:
            setattr(self, field, None)
        self._access_token = None
        if api is None and (qbo_connection_dict is None or credentials is not None or api_key is not None):
            api = SyncFreedomAPI(credentials, api_key=api_key, base_url=base_url, timeout=timeout, retries=retries)
        self._api = api
        if qbo_connection_dict is not None:
            self._apply(_record_from_legacy(dict(qbo_connection_dict, realm_id=self.realm_id)))
        # As in 1.0, a sign-in passed here wins over a (possibly stale) dict: get a current token now.
        if qbo_connection_dict is None or credentials is not None or api_key is not None:
            self.renew()

    @classmethod
    def _from_record(cls, record, api):
        connection = cls.__new__(cls)
        connection.realm_id = record["realm_id"]
        connection.credentials = None
        for field in cls._FIELDS:
            setattr(connection, field, None)
        connection._access_token = None
        connection._api = api
        connection._apply(record)
        return connection

    def _apply(self, record):
        for field in self._FIELDS:
            if field in record:
                setattr(self, field, record[field])
        if "access_token" in record:
            self._access_token = record["access_token"]

    def __repr__(self):
        return "<SyncFreedomQBOConnection realm_id={0!r} company={1!r} status={2!r}>".format(
            self.realm_id, self.qbo_company_name, self.status)

    @property
    def company_id(self):
        return self.realm_id

    @property
    def access_token(self):
        """The current access token. Fetched from SyncFreedom on first use when the company came from a list."""
        if self._access_token is None and self._api is not None:
            self.renew()
        return self._access_token

    @access_token.setter
    def access_token(self, value):
        self._access_token = value

    @property
    def can_renew(self):
        """False when built from a dict alone, with no way to reach SyncFreedom."""
        return self._api is not None

    def needs_renewal(self, margin=RENEW_MARGIN):
        if self._access_token is None:
            return True
        if self.expires_at is None:
            return False
        return _now() >= self.expires_at - margin

    def renew(self):
        """Ask SyncFreedom for a current access token. SyncFreedom refreshes it with Intuit when it is close to expiry."""
        if self._api is None:
            raise SyncFreedomError("This connection was built from a dict without credentials or an API key, "
                                   "so it cannot get a new token.")
        self._apply(self._api.get_token(self.realm_id))
        return self


class SyncFreedomQBOConnections(object):
    """Every QuickBooks Online company connected under one SyncFreedom account.

    SyncFreedomQBOConnections(credentials)              # email and password
    SyncFreedomQBOConnections(api_key="sf_live_...")
    """

    def __init__(self, credentials=None, *, api_key=None, base_url=None, timeout=DEFAULT_TIMEOUT,
                 retries=DEFAULT_RETRIES, api=None):
        self.credentials = credentials
        self._api = api or SyncFreedomAPI(credentials, api_key=api_key, base_url=base_url, timeout=timeout,
                                          retries=retries)
        self.qbo_connections = [SyncFreedomQBOConnection._from_record(record, self._api)
                                for record in self._api.list_companies()]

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
        go to the wrong books."""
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


class SyncFreedomAuthClient(AuthClient):
    """The auth client python-quickbooks expects, backed by a SyncFreedomQBOConnection.

    refresh() asks SyncFreedom for a current token instead of calling Intuit, because SyncFreedom holds the refresh
    token. Intuit's discovery document is fetched only if get_user_info() is called.
    """

    def __init__(self, qbo_connection, environment=Environments.PRODUCTION):
        requests.Session.__init__(self)  # not AuthClient.__init__, which fetches Intuit's discovery document
        self.qbo_connection = qbo_connection
        self.client_id = None
        self.client_secret = None
        self.redirect_uri = None
        self.state_token = None
        self.environment = str(environment).lower()
        self.auth_endpoint = None
        self.token_endpoint = None
        self.revoke_endpoint = None
        self.issuer_uri = None
        self.jwks_uri = None
        self.user_info_url = None
        self.realm_id = qbo_connection.realm_id
        self.id_token = None
        self._copy_tokens()

    def _copy_tokens(self):
        connection = self.qbo_connection
        self.access_token = connection.access_token
        self.expires_in = connection.access_token_expires_in_seconds
        self.refresh_token = connection.refresh_token
        self.x_refresh_token_expires_in = connection.x_refresh_token_expires_in_seconds

    def get_authorization_url(self, scopes, state_token=None):
        return "not_supported"  # companies are connected in the SyncFreedom dashboard

    def get_bearer_token(self, auth_code, realm_id=None):
        pass

    def refresh(self, refresh_token=None):
        """Get a current access token from SyncFreedom. `refresh_token` is ignored."""
        self.qbo_connection.renew()
        self._copy_tokens()

    def revoke(self, token=None):
        pass  # revoking would disconnect the company for every script and the MCP server; use the dashboard

    def get_user_info(self, access_token=None):
        """Intuit's User Info for the token. Works only if the company was connected with OpenID scopes."""
        token = access_token or self.access_token
        if token is None:
            raise ValueError("Access token not specified")
        if self.user_info_url is None:
            self.user_info_url = get_discovery_doc(self.environment, session=self)["userinfo_endpoint"]
        headers = {"Authorization": "Bearer {0}".format(token)}
        return send_request("GET", self.user_info_url, headers, self, session=self)


def _environment(connection, sandbox):
    """SyncFreedom's word on the environment when it gives one, else the sandbox flag.

    Current servers send base_url for both sign-ins; only older ones leave it out of the password endpoints."""
    if connection.base_url:
        server = Environments.SANDBOX if "sandbox" in connection.base_url else Environments.PRODUCTION
        if sandbox is not None and bool(sandbox) != (server == Environments.SANDBOX):
            warnings.warn("sandbox={0} ignored: SyncFreedom says this company is in {1}. The sandbox argument will "
                          "be removed in 2.0.".format(sandbox, server), DeprecationWarning, stacklevel=3)
        return server
    return Environments.SANDBOX if sandbox else Environments.PRODUCTION


def _choose_connection(company_id, company_name, api):
    """The company by realm id, else by name, else the account's only connected company."""
    if company_id is not None:
        return SyncFreedomQBOConnection(company_id, api=api)
    connections = SyncFreedomQBOConnections(api=api)
    if company_name is not None:
        return connections.get_from_company_name(company_name)
    # An API-key list also shows companies that need reconnecting; the password list never does.
    connected = [c for c in connections if c.status in (None, "connected")]
    if len(connected) == 1:
        return connected[0]
    if not connected:
        raise CompanyNotFoundError("No companies are connected under this SyncFreedom account. {0}".format(
            connections._reconnect_hint()))
    raise ValueError("This SyncFreedom account has {0} connected companies; pass company_id or company_name. "
                     "Companies: {1}".format(len(connected), ", ".join(
                         "{0!r} ({1})".format(c.qbo_company_name, c.realm_id) for c in connected)))


class SyncFreedomQuickBooks(QuickBooks):
    """python-quickbooks' QuickBooks client for a company connected on SyncFreedom.com.

    SyncFreedomQuickBooks()                                  # the account's only company; sign-in found on its own
    SyncFreedomQuickBooks(company_name="Acme Hardware")
    SyncFreedomQuickBooks(company_id="4620816365170156840", credentials=credentials)
    SyncFreedomQuickBooks(company_id="4620816365170156840", api_key="sf_live_...")
    SyncFreedomQuickBooks.from_connection(connections.get_from_company_name("Acme Hardware"))

    With no sign-in passed, it is found as SyncFreedomAPI describes (environment variables, then config files).
    Before each request it gets a new access token from SyncFreedom if the current one has less than RENEW_MARGIN
    left, and once more if QuickBooks answers 401.
    """

    def __new__(cls, company_id=None, credentials=None, sandbox=None, *, company_name=None, api_key=None,
                base_url=None, timeout=None, retries=None, api=None, connection=None, **kwargs):
        if connection is None:
            connection = _choose_connection(company_id, company_name, api or SyncFreedomAPI(
                credentials, api_key=api_key, base_url=base_url,
                timeout=DEFAULT_TIMEOUT if timeout is None else timeout,
                retries=DEFAULT_RETRIES if retries is None else retries))
        else:
            # The connection already carries its sign-in, server and retry settings; these would silently not apply.
            ignored = [name for name, value in (("credentials", credentials), ("company_name", company_name),
                                                ("api_key", api_key), ("base_url", base_url), ("timeout", timeout),
                                                ("retries", retries), ("api", api)) if value is not None]
            if ignored:
                raise ValueError("{0} cannot be combined with connection=; the connection's own sign-in and settings "
                                 "are used.".format(", ".join(ignored)))
        if company_id is not None and str(company_id) != connection.realm_id:
            raise ValueError("company_id {0} does not match the connection's realm id {1}.".format(
                company_id, connection.realm_id))

        instance = object.__new__(cls)
        instance.company_id = connection.realm_id
        instance.connection = connection
        # A company from an API-key list has no token yet; fetching it also tells us the environment.
        access_token = connection.access_token
        environment = _environment(connection, sandbox)
        instance.sandbox = environment == Environments.SANDBOX
        if "auth_client" in kwargs:
            instance.auth_client = kwargs["auth_client"]
            instance.auth_client.access_token = access_token
        else:
            instance.auth_client = SyncFreedomAuthClient(connection, environment)
        instance.refresh_token = connection.refresh_token
        instance.refresh_token = instance._start_session()

        instance.minorversion = kwargs.get("minorversion") or connection.minorversion or DEFAULT_MINOR_VERSION
        instance.invoice_link = kwargs.get("invoice_link", False)
        if "verifier_token" in kwargs:
            instance.verifier_token = kwargs.get("verifier_token")
        if "use_decimal" in kwargs:
            instance.use_decimal = kwargs.get("use_decimal")
        return instance

    @classmethod
    def from_connection(cls, connection, **kwargs):
        """A client for a company from SyncFreedomQBOConnections, reusing its sign-in and token."""
        return cls(connection=connection, **kwargs)

    @property
    def api_url(self):
        base_url = getattr(self.connection, "base_url", None)
        if base_url:
            return base_url.rstrip("/") + "/v3"
        return self.sandbox_api_url_v3 if self.sandbox else self.api_url_v3

    def _start_session(self):
        if self.auth_client.access_token is None:
            self.auth_client.refresh(refresh_token=self.refresh_token)
        self.session = SyncFreedomOAuth2Session(access_token=self.auth_client.access_token)
        return self.auth_client.refresh_token

    def renew_token(self):
        """Get a current access token from SyncFreedom now. Returns True if the token changed."""
        old_token = self.session.access_token if self.session is not None else None
        # Always this client's connection, which is what process_request checks for expiry. A supplied auth client
        # may hold a different connection object, even one that cannot renew.
        self.connection.renew()
        if isinstance(self.auth_client, SyncFreedomAuthClient) and self.auth_client.qbo_connection is self.connection:
            self.auth_client._copy_tokens()
        else:
            self.auth_client.access_token = self.connection.access_token
        if isinstance(self.session, OAuth2Session):
            # Keep the session itself, with any proxies, certificates, adapters or hooks set on it.
            self.session.token = {"access_token": self.auth_client.access_token, "token_type": "Bearer"}
        else:
            self.session = SyncFreedomOAuth2Session(access_token=self.auth_client.access_token)
        return self.auth_client.access_token != old_token

    def process_request(self, request_type, url, headers="", params="", data=""):
        if not headers:
            headers = {}
        if self.connection.can_renew and self.connection.needs_renewal():
            self.renew_token()
        response = super().process_request(request_type, url, headers=headers, params=params, data=data)
        if response.status_code == 401 and self.connection.can_renew and self.renew_token():
            response = super().process_request(request_type, url, headers=headers, params=params, data=data)
        return response
