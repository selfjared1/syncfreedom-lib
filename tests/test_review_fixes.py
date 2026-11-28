"""Regression tests for the code-review findings fixed before 1.1.0."""

import requests

from syncfreedom import SyncFreedomAPI, SyncFreedomQBOConnection, SyncFreedomQuickBooks

from .support import LEGACY_LIST, LEGACY_ONE, REALM, SyncFreedomTestCase, legacy_page, legacy_result, response


class ReviewFixTests(SyncFreedomTestCase):
    def test_default_section_is_not_merged_into_the_credentials(self):
        self.write(self.work / "config.ini",
                   "[DEFAULT]\nbase_url = http://other.example\npassword = dbpass\n"
                   "[SYNCFREEDOM_CREDENTIALS]\napi_key = sf_live_file\n")
        api = SyncFreedomAPI()
        self.assertEqual(api.base_url, "https://syncfreedom.com")
        self.assertEqual(api._authorization, "Bearer sf_live_file")

    def test_certificate_and_proxy_errors_are_not_retried(self):
        for error in (requests.exceptions.SSLError("bad certificate"), requests.exceptions.ProxyError("refused")):
            with self.subTest(error=type(error).__name__):
                self.net.reset()
                self.net.add(LEGACY_ONE, error)
                with self.assertRaises(type(error)):
                    SyncFreedomAPI(self.credentials).get_token(REALM)
                self.assertEqual(self.net.sleeps, [])
                self.assertEqual(len(self.net.calls), 1)

    def test_relative_next_links_stay_on_the_listing_path(self):
        for next_link in ("?after=1", "qbo_connections?after=1", "/api/qbo_connections?after=1"):
            with self.subTest(next_link=next_link):
                self.net.reset()
                self.net.add(LEGACY_LIST, response(body=legacy_page(legacy_result("1", "One"), next_url=next_link)))
                self.net.add(LEGACY_LIST + "?after=1", response(body=legacy_page(legacy_result("2", "Two"))))
                records = SyncFreedomAPI(self.credentials).list_companies()
                self.assertEqual([record["realm_id"] for record in records], ["1", "2"])

    def test_sign_in_arguments_with_connection_are_refused(self):
        connection = SyncFreedomQBOConnection(REALM, qbo_connection_dict=legacy_result())
        extras = [{"credentials": {"api_key": "sf_live_x"}}, {"api_key": "sf_live_x"},
                  {"base_url": "http://127.0.0.1:8000"}, {"retries": 0}, {"timeout": 5}, {"company_name": "Acme"}]
        for extra in extras:
            with self.subTest(extra=extra):
                with self.assertRaisesRegex(ValueError, "connection="):
                    SyncFreedomQuickBooks.from_connection(connection, **extra)

    def test_dict_plus_credentials_gets_a_current_token_as_in_1_0(self):
        self.net.add(LEGACY_ONE, response(body=legacy_page(legacy_result(token="access-current"))))
        connection = SyncFreedomQBOConnection(REALM, self.credentials,
                                              qbo_connection_dict=legacy_result(token="cached-stale"))
        self.assertEqual(connection.access_token, "access-current")
        self.assertEqual(len(self.net.calls), 1)
