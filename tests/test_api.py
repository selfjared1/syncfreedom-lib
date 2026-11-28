import datetime as dt
import os
from base64 import b64decode
from unittest import mock

import syncfreedom.client as client_module
from syncfreedom import (
    AuthenticationError,
    CompanyNotFoundError,
    IntuitUnavailableError,
    NeedsReauthorizationError,
    PermissionDeniedError,
    RateLimitedError,
    SubscriptionInactiveError,
    SyncFreedomAPI,
    SyncFreedomError,
)

from .support import LEGACY_LIST, LEGACY_ONE, REALM, SF, TOKEN, V1_LIST, SyncFreedomTestCase, legacy_page, \
    legacy_result, response, v1_token


class SignInTests(SyncFreedomTestCase):
    def test_password_sign_in_sends_utf8_basic_auth(self):
        self.net.add(LEGACY_ONE, response(body=legacy_page(legacy_result())))
        record = SyncFreedomAPI(self.credentials).get_token(REALM)

        call = self.net.calls[0]
        scheme, value = call.headers["Authorization"].split(" ")
        self.assertEqual(scheme, "Basic")
        self.assertEqual(b64decode(value).decode("utf-8"), "bookkeeper@example.com:pässword")
        self.assertEqual(call.params, {"realm_id": REALM})
        self.assertEqual(call.timeout, client_module.DEFAULT_TIMEOUT)
        self.assertTrue(call.headers["User-Agent"].startswith("syncfreedom-python/"))
        self.assertEqual(record["access_token"], "access-1")
        self.assertEqual(record["qbo_company_name"], "Acme Hardware")
        remaining = record["expires_at"] - dt.datetime.now(dt.timezone.utc)
        self.assertTrue(dt.timedelta(minutes=59) < remaining <= dt.timedelta(hours=1))

    def test_api_key_sign_in(self):
        ways = {
            "api_key argument": lambda: SyncFreedomAPI(api_key="sf_live_abc"),
            "api_key in credentials": lambda: SyncFreedomAPI({"api_key": "sf_live_abc", "username": "", "password": ""}),
        }
        for way, make_api in ways.items():
            with self.subTest(way):
                self.net.reset()
                self.net.add(TOKEN, response(body=v1_token(minorversion=75)))
                record = make_api().get_token(REALM)

                self.assertEqual(self.net.calls[0].headers["Authorization"], "Bearer sf_live_abc")
                self.assertEqual(record["access_token"], "access-1")
                self.assertEqual(record["base_url"], "https://quickbooks.api.intuit.com")
                self.assertEqual(record["minorversion"], 75)
                self.assertEqual(record["expires_at"], dt.datetime(2099, 1, 1, tzinfo=dt.timezone.utc))
                self.assertIsNone(record["refresh_token"])

    def test_api_key_from_environment(self):
        os.environ["SYNCFREEDOM_API_KEY"] = "sf_live_env"
        self.assertTrue(SyncFreedomAPI().uses_api_key)
        self.assertEqual(SyncFreedomAPI()._authorization, "Bearer sf_live_env")

    def test_nothing_to_sign_in_with(self):
        with self.assertRaises(ValueError):
            SyncFreedomAPI()
        with self.assertRaises(ValueError):
            SyncFreedomAPI({"username": "bookkeeper@example.com"})

    def test_base_url_from_argument_environment_or_module(self):
        self.assertEqual(SyncFreedomAPI(self.credentials).base_url, "https://syncfreedom.com")
        self.assertEqual(SyncFreedomAPI(self.credentials, base_url="http://127.0.0.1:8000/").base_url,
                         "http://127.0.0.1:8000")
        os.environ["SYNCFREEDOM_URL"] = "http://localhost:8000"
        self.assertEqual(SyncFreedomAPI(self.credentials).base_url, "http://localhost:8000")
        del os.environ["SYNCFREEDOM_URL"]
        with mock.patch.object(client_module, "sync_freedom_url", "http://dev.test"):
            self.assertEqual(SyncFreedomAPI(self.credentials).base_url, "http://dev.test")

    def test_password_is_not_in_repr(self):
        self.assertNotIn("pässword", repr(SyncFreedomAPI(self.credentials)))


class ErrorTests(SyncFreedomTestCase):
    def test_errors_carry_syncfreedoms_message(self):
        cases = [
            (401, {"detail": "Send your SyncFreedom email and password"}, AuthenticationError),
            (402, {"detail": "Subscription inactive"}, SubscriptionInactiveError),
            (403, {"error": "insufficient_scope", "message": "needs Allow writes"}, PermissionDeniedError),
            (404, {"error": "not_found", "message": "That realm is not connected"}, CompanyNotFoundError),
            (409, {"detail": "Reconnect Acme Hardware"}, NeedsReauthorizationError),
            (500, None, SyncFreedomError),
        ]
        for status, body, error_class in cases:
            with self.subTest(status=status):
                self.net.reset()
                self.net.add(LEGACY_ONE, response(status, body, text="Server Error"))
                with self.assertRaises(error_class) as caught:
                    SyncFreedomAPI(self.credentials).get_token(REALM)
                expected = (body or {}).get("detail") or (body or {}).get("message") or "Server Error"
                self.assertEqual(caught.exception.detail, expected)
                self.assertEqual(caught.exception.status_code, status)
                self.assertIsInstance(caught.exception, SyncFreedomError)

    def test_retry_after(self):
        for status, error_class in [(429, RateLimitedError), (503, IntuitUnavailableError)]:
            with self.subTest(status=status):
                self.net.reset()
                self.net.add(LEGACY_ONE, response(status, {"detail": "wait"}, headers={"Retry-After": "60"}))
                with self.assertRaises(error_class) as caught:
                    SyncFreedomAPI(self.credentials).get_token(REALM)
                self.assertEqual(caught.exception.retry_after, 60)

    def test_unknown_company_is_company_not_found(self):
        self.net.add(LEGACY_ONE, response(body=legacy_page()))
        with self.assertRaises(CompanyNotFoundError):
            SyncFreedomAPI(self.credentials).get_token(REALM)
        with self.assertRaises(ValueError):  # what 1.0 callers caught for a missing company
            SyncFreedomAPI(self.credentials).get_token(REALM)


class ListingTests(SyncFreedomTestCase):
    def test_pages_are_followed_on_the_configured_server(self):
        # The server builds `next` from its own SITE_URL; credentials must still go only to the configured server.
        self.net.add("http://127.0.0.1:8000/api/qbo_connections", response(body=legacy_page(
            legacy_result("1", "One"), next_url="https://elsewhere.example/api/qbo_connections?after=1")))
        self.net.add("http://127.0.0.1:8000/api/qbo_connections?after=1",
                     response(body=legacy_page(legacy_result("2", "Two"))))

        records = SyncFreedomAPI(self.credentials, base_url="http://127.0.0.1:8000").list_companies()

        self.assertEqual([record["realm_id"] for record in records], ["1", "2"])
        self.assertTrue(all(call.url.startswith("http://127.0.0.1:8000/") for call in self.net.calls))

    def test_page_limit_with_more_pages_left_is_an_error(self):
        for page in range(3):
            url = LEGACY_LIST + ("?after={0}".format(page) if page else "")
            self.net.add(url, response(body=legacy_page(legacy_result(str(page + 1)),
                                                        next_url=LEGACY_LIST + "?after={0}".format(page + 1))))
        with mock.patch.object(client_module, "MAX_PAGES", 2):
            with self.assertRaisesRegex(SyncFreedomError, "incomplete"):
                SyncFreedomAPI(self.credentials).list_companies()

    def test_repeated_page_is_an_error(self):
        self.net.add(LEGACY_LIST, response(body=legacy_page(legacy_result(), next_url=LEGACY_LIST)))
        with self.assertRaisesRegex(SyncFreedomError, "incomplete"):
            SyncFreedomAPI(self.credentials).list_companies()

    def test_empty_account_lists_no_companies(self):
        self.net.add(LEGACY_LIST, response(body=legacy_page()))
        self.assertEqual(SyncFreedomAPI(self.credentials).list_companies(), [])

    def test_api_key_list_has_names_but_no_tokens(self):
        self.net.add(V1_LIST, response(body={"companies": [
            {"realm_id": "1", "name": "One", "status": "connected"},
            {"realm_id": "2", "name": "Two", "status": "needs_reauth"},
        ]}))
        records = SyncFreedomAPI(api_key="sf_live_abc").list_companies()
        self.assertEqual(records, [
            {"realm_id": "1", "qbo_company_name": "One", "status": "connected"},
            {"realm_id": "2", "qbo_company_name": "Two", "status": "needs_reauth"},
        ])
        self.assertTrue(all(call.url.startswith(SF) for call in self.net.calls))
