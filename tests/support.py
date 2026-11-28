"""Shared test helpers: a fake network, canned SyncFreedom responses, and a TestCase that isolates each test."""

import json
import os
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlsplit

import requests

SF = "https://syncfreedom.com"
QBO = "https://quickbooks.api.intuit.com"
SANDBOX = "https://sandbox-quickbooks.api.intuit.com"
REALM = "4620816365170156840"

LEGACY_ONE = SF + "/api/qbo_connection"
LEGACY_LIST = SF + "/api/qbo_connections"
V1_LIST = SF + "/api/v1/qbo/companies/"
TOKEN = SF + "/api/v1/qbo/companies/{0}/token/".format(REALM)

CUSTOMERS = {"QueryResponse": {"Customer": [{"Id": "1", "DisplayName": "Ada"}]}}
PASSWORD_INI = "[SYNCFREEDOM_CREDENTIALS]\nusername = bookkeeper@example.com\npassword = 100%secret\n"
API_KEY_INI = "[SYNCFREEDOM_CREDENTIALS]\napi_key = sf_live_file\n"
SECRET = "sf_live_SYNTHETIC_SECRET_123"

# Every environment variable the package reads; each test starts with none of them set.
ENVIRONMENT = ("SYNCFREEDOM_API_KEY", "SYNCFREEDOM_USERNAME", "SYNCFREEDOM_PASSWORD", "SYNCFREEDOM_CONFIG",
               "SYNCFREEDOM_URL")


def query_url(base=QBO):
    return "{0}/v3/company/{1}/query".format(base, REALM)


def response(status=200, body=None, headers=None, text=None):
    r = requests.Response()
    r.status_code = status
    r.reason = {200: "OK", 401: "Unauthorized"}.get(status, "")
    r._content = (json.dumps(body) if body is not None else (text or "")).encode("utf-8")
    r.encoding = "utf-8"
    r.headers.update(headers or {})
    return r


def legacy_result(realm_id=REALM, name="Acme Hardware", token="access-1", seconds=3600):
    return {
        "qbo_company_name": name,
        "last_refreshed_dt": "2026-11-28T15:00:00Z",
        "access_token": token,
        "access_token_expires_in_seconds": seconds,
        "refresh_token": "managed-by-syncfreedom",
        "x_refresh_token_expires_in_seconds": 8640000,
        "realm_id": realm_id,
    }


def legacy_page(*results, next_url=None):
    return {"count": len(results), "next": next_url, "previous": None, "results": list(results)}


def v1_token(realm_id=REALM, token="access-1", expires_at="2099-01-01T00:00:00Z",
             base_url=QBO, minorversion=75, name="Acme Hardware"):
    return {"realm_id": realm_id, "name": name, "access_token": token, "expires_at": expires_at,
            "base_url": base_url, "minorversion": minorversion}


class FakeNet:
    """Stands in for every HTTP request. Routes are keyed by host and path (plus the query when the URL has one).

    A route's responses are used in order; the last one repeats, and an exception in the list is raised. An unrouted
    request fails the test, so nothing reaches Intuit's discovery document or any other host by accident.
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

    def request(self, method, url, params=None, headers=None, data=None, timeout=None, **kwargs):
        self.calls.append(SimpleNamespace(method=method, url=url, params=params, headers=dict(headers or {}),
                                          data=data, timeout=timeout))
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

    self.net      the FakeNet every requests.Session (SyncFreedom and QuickBooks alike) goes through
    self.work     the working folder (where config.ini is looked for)
    self.home     the home folder (where .syncfreedom.ini is looked for)
    """

    credentials = {"username": "bookkeeper@example.com", "password": "pässword"}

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

    def authorization(self):
        return self.net.calls[0].headers["Authorization"]
