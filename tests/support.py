"""Shared test helpers: a fake network, a fake SyncFreedom proxy that follows the contract, and a TestCase that
isolates each test."""

import json
import os
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlsplit

import requests

REAL_SESSION_REQUEST = requests.Session.request  # for tests that go through requests' own preparation

SF = "https://syncfreedom.com"
REALM = "4620816365170156840"
OTHER_REALM = "9130354123456789012"
KEY = "sf_live_abc"

COMPANIES = SF + "/api/v1/qbo/companies/"
PROXY = SF + "/qbo/v3/company/" + REALM + "/"

CUSTOMERS = {"QueryResponse": {"Customer": [{"Id": "1", "DisplayName": "Ada"}]}}
CUSTOMER = {"Customer": {"Id": "1", "DisplayName": "Ada", "SyncToken": "0"}}
FAULT = {"Fault": {"Error": [{"Message": "Duplicate Name Exists Error", "Detail": "The name supplied already exists.",
                              "code": "6240"}], "type": "ValidationFault"}}
PASSWORD_INI = "[SYNCFREEDOM_CREDENTIALS]\nusername = bookkeeper@example.com\npassword = 100%secret\n"
API_KEY_INI = "[SYNCFREEDOM_CREDENTIALS]\napi_key = sf_live_file\n"
SECRET = "sf_live_SYNTHETIC_SECRET_123"

# Every environment variable the package reads; each test starts with none of them set.
ENVIRONMENT = ("SYNCFREEDOM_API_KEY", "SYNCFREEDOM_USERNAME", "SYNCFREEDOM_PASSWORD", "SYNCFREEDOM_CONFIG",
               "SYNCFREEDOM_URL")


def proxy(rest, realm=REALM, base=SF):
    """A proxy URL: <base>/qbo/v3/company/<realm>/<rest>."""
    return "{0}/qbo/v3/company/{1}/{2}".format(base, realm, rest)


def response(status=200, body=None, headers=None, text=None, content=None):
    r = requests.Response()
    r.status_code = status
    r.reason = {200: "OK", 401: "Unauthorized"}.get(status, "")
    if content is not None:
        r._content = content
    else:
        r._content = (json.dumps(body) if body is not None else (text or "")).encode("utf-8")
        r.encoding = "utf-8"
    r.headers.update(headers or {})
    return r


def refusal(status, error, message="Refused.", retry_after=None, **fields):
    """One of SyncFreedom's own refusals: {"error", "message"} plus the X-SyncFreedom-Error header."""
    headers = {"X-SyncFreedom-Error": "1", "Content-Type": "application/json"}
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return response(status, dict({"error": error, "message": message}, **fields), headers=headers)


def company(realm_id=REALM, name="Acme Hardware", status="connected", sandbox=False, reads=312, left=88, paid=0,
            budget_cents=1000):
    """One entry of the company list, as the contract gives it."""
    return {"realm_id": realm_id, "name": name, "status": status, "sandbox": sandbox, "reads_this_month": reads,
            "included_left": left, "paid_reads_this_month": paid, "monthly_budget_cents": budget_cents}


def company_list(*companies, credit_balance="$23.486", credit_balance_mills=23486):
    """GET /api/v1/qbo/companies/: the balance as a display string and as integer mills, and the companies."""
    return response(body={"credit_balance": credit_balance, "credit_balance_mills": credit_balance_mills,
                          "companies": list(companies)})


class FakeNet:
    """Stands in for every HTTP request. Routes are keyed by host and path (plus the query when the URL has one).

    A route's responses are used in order; the last one repeats, and an exception in the list is raised. An unrouted
    request fails the test, so nothing reaches Intuit or any other host by accident.
    """

    def __init__(self):
        self.routes = {}
        self.calls = []
        self.sleeps = []

    def reset(self):
        self.routes.clear()
        self.calls.clear()
        self.sleeps.clear()

    def add(self, url, *responses):
        self.routes.setdefault(self._key(url), []).extend(responses)

    @staticmethod
    def _key(url):
        parts = urlsplit(url)
        return "{0}{1}{2}".format(parts.netloc, parts.path, "?" + parts.query if parts.query else "")

    def calls_to(self, url):
        key = self._key(url)
        return [call for call in self.calls if self._key(call.url) == key]

    def request(self, method, url, params=None, headers=None, data=None, timeout=None, allow_redirects=True,
                auth=None, **kwargs):
        headers = dict(headers or {})
        if auth is not None:  # what requests does with a request's own auth handler
            auth(SimpleNamespace(headers=headers))
        self.calls.append(SimpleNamespace(method=method, url=url, params=params, headers=headers,
                                          data=data, timeout=timeout, allow_redirects=allow_redirects))
        key = self._key(url)
        if key not in self.routes:
            raise AssertionError("Unexpected request: {0} {1}".format(method, url))
        queue = self.routes[key]
        result = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(result, Exception):
            raise result
        return result


class SyncFreedomTestCase(unittest.TestCase):
    """Each test gets a fake network, no real sleeping, and an empty working folder, home folder and environment, so
    nothing on the machine running the tests is picked up as a sign-in.

    self.net      the FakeNet every requests.Session goes through
    self.work     the working folder (where config.ini is looked for)
    self.home     the home folder (where .syncfreedom.ini is looked for)
    """

    def setUp(self):
        super().setUp()
        self.net = FakeNet()
        net = self.net

        def request(session, method, url, **kwargs):
            return net.request(method, url, **kwargs)

        self.patch(mock.patch.object(requests.Session, "request", request))
        self.patch(mock.patch("syncfreedom.client._sleep", net.sleeps.append))

        folders = tempfile.TemporaryDirectory()
        self.addCleanup(folders.cleanup)
        root = pathlib.Path(folders.name)
        self.work, self.home = root / "work", root / "home"
        self.work.mkdir()
        self.home.mkdir()
        previous = os.getcwd()
        os.chdir(str(self.work))
        self.addCleanup(os.chdir, previous)  # runs before the folders are removed

        self.patch(mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)}))
        for name in ENVIRONMENT:
            os.environ.pop(name, None)  # restored when the patch.dict above stops

    def patch(self, patcher):
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def write(self, path, text, encoding="utf-8"):
        path.write_text(text, encoding=encoding)
        return path

    def qb(self, **kwargs):
        """A client for REALM signed in with KEY; nothing is sent until the first request."""
        from syncfreedom import SyncFreedomQuickBooks

        kwargs.setdefault("company_id", REALM)
        kwargs.setdefault("api_key", KEY)
        return SyncFreedomQuickBooks(**kwargs)
