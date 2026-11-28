"""Sign-in found on its own, the company chosen on its own, and brief outages ridden out."""

import datetime as dt
import os
from base64 import b64decode
from email.utils import format_datetime
from unittest import mock

import requests
from quickbooks.objects.customer import Customer

import syncfreedom.client as client_module
from syncfreedom import (
    AmbiguousCompanyError,
    CompanyNotFoundError,
    IntuitUnavailableError,
    RateLimitedError,
    SyncFreedomAPI,
    SyncFreedomQuickBooks,
)
from syncfreedom.client import _retry_after

from .support import API_KEY_INI, CUSTOMERS, LEGACY_LIST, LEGACY_ONE, PASSWORD_INI, REALM, SECRET, TOKEN, V1_LIST, \
    SyncFreedomTestCase, legacy_page, legacy_result, query_url, response, v1_token

OTHER_ACCOUNT_INI = "[SYNCFREEDOM_CREDENTIALS]\napi_key = sf_live_other\n"


class FindingTheSignInTests(SyncFreedomTestCase):
    def test_config_ini_in_the_working_folder(self):
        path = self.write(self.work / "config.ini", API_KEY_INI)
        api = SyncFreedomAPI()
        self.assertEqual(api._authorization, "Bearer sf_live_file")
        self.assertEqual(api.credentials_source, str(path))

    def test_syncfreedom_ini_in_the_home_folder(self):
        self.write(self.home / ".syncfreedom.ini", PASSWORD_INI)
        api = SyncFreedomAPI()
        self.assertFalse(api.uses_api_key)
        self.assertTrue(api.credentials_source.endswith(".syncfreedom.ini"))

    def test_config_ini_without_the_section_is_skipped(self):
        self.write(self.work / "config.ini", "[OTHER_APP]\nkey = value\n")
        self.write(self.home / ".syncfreedom.ini", API_KEY_INI)
        self.assertEqual(SyncFreedomAPI()._authorization, "Bearer sf_live_file")

    def test_syncfreedom_config_names_the_file(self):
        path = self.write(self.work / "elsewhere.ini", API_KEY_INI)
        os.environ["SYNCFREEDOM_CONFIG"] = str(path)
        self.assertEqual(SyncFreedomAPI()._authorization, "Bearer sf_live_file")
        os.environ["SYNCFREEDOM_CONFIG"] = str(self.work / "missing.ini")
        with self.assertRaisesRegex(ValueError, "missing.ini"):
            SyncFreedomAPI()

    def test_credentials_can_be_a_file_path(self):
        path = self.write(self.work / "mine.ini", PASSWORD_INI)
        self.net.add(LEGACY_ONE, response(body=legacy_page(legacy_result())))
        SyncFreedomAPI(str(path)).get_token(REALM)
        self.assertTrue(self.authorization().startswith("Basic "))
        with self.assertRaises(ValueError):
            SyncFreedomAPI(str(self.work / "missing.ini"))

    def test_password_with_percent_sign_is_read_as_written(self):
        self.write(self.work / "config.ini", PASSWORD_INI)
        self.net.add(LEGACY_ONE, response(body=legacy_page(legacy_result())))
        SyncFreedomAPI().get_token(REALM)
        self.assertEqual(b64decode(self.authorization().split(" ")[1]).decode(), "bookkeeper@example.com:100%secret")

    def test_environment_variables_come_before_files(self):
        self.write(self.work / "config.ini", API_KEY_INI)
        os.environ["SYNCFREEDOM_USERNAME"] = "bookkeeper@example.com"
        os.environ["SYNCFREEDOM_PASSWORD"] = "secret"
        self.assertFalse(SyncFreedomAPI().uses_api_key)
        os.environ["SYNCFREEDOM_API_KEY"] = "sf_live_env"
        self.assertEqual(SyncFreedomAPI()._authorization, "Bearer sf_live_env")

    def test_config_file_can_name_the_server(self):
        self.write(self.work / "config.ini", API_KEY_INI + "base_url = http://127.0.0.1:8000/\n")
        self.assertEqual(SyncFreedomAPI().base_url, "http://127.0.0.1:8000")

    def test_no_sign_in_anywhere_says_where_it_looked(self):
        with self.assertRaisesRegex(ValueError, "config.ini"):
            SyncFreedomAPI()


class ConfigFileEncodingTests(SyncFreedomTestCase):
    def test_config_saved_with_a_byte_order_mark(self):
        self.write(self.work / "config.ini", API_KEY_INI, encoding="utf-8-sig")
        self.assertEqual(SyncFreedomAPI()._authorization, "Bearer sf_live_file")

    def test_config_saved_as_utf16_or_utf32_with_a_byte_order_mark(self):
        self.write(self.home / ".syncfreedom.ini", OTHER_ACCOUNT_INI)
        for encoding in ("utf-16", "utf-32"):  # with a byte-order mark; utf-16 is what PowerShell 5.1's > writes
            with self.subTest(encoding=encoding):
                self.write(self.work / "config.ini", API_KEY_INI, encoding=encoding)
                self.assertEqual(SyncFreedomAPI()._authorization, "Bearer sf_live_file")

    def test_unreadable_encoding_fails_instead_of_switching_accounts(self):
        self.write(self.home / ".syncfreedom.ini", API_KEY_INI)  # a different account
        for encoding in ("utf-16-be", "utf-16-le", "utf-32-le"):  # no byte-order mark
            with self.subTest(encoding=encoding):
                self.write(self.work / "config.ini", "[SYNCFREEDOM_CREDENTIALS]\napi_key = {0}\n".format(SECRET),
                           encoding=encoding)
                with self.assertRaisesRegex(ValueError, "save it as UTF-8") as caught:
                    SyncFreedomQuickBooks()
                self.assertNotIn(SECRET, str(caught.exception))
                self.assertIsNone(caught.exception.__context__)
                self.assertEqual(self.net.calls, [])

    def test_unparseable_config_ini_is_skipped_unless_named(self):
        self.write(self.work / "config.ini", "not an ini file\n")
        (self.work / "latin1.ini").write_bytes(b"[SYNCFREEDOM_CREDENTIALS]\napi_key = caf\xe9\n")
        self.write(self.home / ".syncfreedom.ini", API_KEY_INI)
        self.assertEqual(SyncFreedomAPI()._authorization, "Bearer sf_live_file")
        with self.assertRaisesRegex(ValueError, "Could not read"):
            SyncFreedomAPI(str(self.work / "config.ini"))
        os.environ["SYNCFREEDOM_CONFIG"] = str(self.work / "latin1.ini")
        with self.assertRaisesRegex(ValueError, "Could not read"):
            SyncFreedomAPI()

    def test_unrelated_utf16_file_is_skipped(self):
        self.write(self.work / "config.ini", "[OTHER_APP]\nkey = value\n", encoding="utf-16")
        self.write(self.home / ".syncfreedom.ini", API_KEY_INI)
        self.assertEqual(SyncFreedomAPI()._authorization, "Bearer sf_live_file")


class BrokenConfigFileTests(SyncFreedomTestCase):
    def test_broken_syncfreedom_config_fails_instead_of_falling_back(self):
        self.write(self.home / ".syncfreedom.ini", API_KEY_INI)  # a different account
        broken_files = {
            "duplicate entry": "[SYNCFREEDOM_CREDENTIALS]\napi_key = sf_live_one\napi_key = {0}\n".format(SECRET),
            "line missing its =": "[SYNCFREEDOM_CREDENTIALS]\n{0}\n".format(SECRET),
            "text before the first section": "{0}\n[SYNCFREEDOM_CREDENTIALS]\napi_key = x\n".format(SECRET),
        }
        for problem, text in broken_files.items():
            with self.subTest(problem):
                self.write(self.work / "config.ini", text)
                with self.assertRaises(ValueError) as caught:
                    SyncFreedomQuickBooks()
                message = str(caught.exception)
                self.assertIn("config.ini", message)
                self.assertIn("line", message)
                self.assertNotIn(SECRET, message)
                self.assertIsNone(caught.exception.__cause__)
                self.assertIsNone(caught.exception.__context__)
                self.assertEqual(self.net.calls, [], "nothing was sent with either account")

    def test_near_miss_section_header_fails_instead_of_switching_accounts(self):
        self.write(self.home / ".syncfreedom.ini", API_KEY_INI)
        for header in ("[syncfreedom_credentials]", "[ SYNCFREEDOM_CREDENTIALS ]"):
            with self.subTest(header=header):
                self.write(self.work / "config.ini", "{0}\napi_key = {1}\n".format(header, SECRET))
                with self.assertRaisesRegex(ValueError, "named exactly") as caught:
                    SyncFreedomAPI()
                self.assertNotIn(SECRET, str(caught.exception))


class ChoosingTheCompanyTests(SyncFreedomTestCase):
    def test_the_only_company_needs_no_id(self):
        self.write(self.work / "config.ini", PASSWORD_INI)
        self.net.add(LEGACY_LIST, response(body=legacy_page(legacy_result())))
        self.net.add(query_url(), response(body=CUSTOMERS))

        qb = SyncFreedomQuickBooks()
        self.assertEqual([customer.DisplayName for customer in Customer.all(qb=qb)], ["Ada"])
        self.assertEqual(qb.company_id, REALM)

    def test_company_by_name(self):
        self.net.add(V1_LIST, response(body={"companies": [
            {"realm_id": "1", "name": "Beta Bakery", "status": "connected"},
            {"realm_id": REALM, "name": "Acme Hardware", "status": "connected"},
        ]}))
        self.net.add(TOKEN, response(body=v1_token()))
        qb = SyncFreedomQuickBooks(company_name="acme hardware", api_key="sf_live_abc")
        self.assertEqual(qb.company_id, REALM)
        self.assertEqual(qb.auth_client.access_token, "access-1")

    def test_several_companies_and_no_choice_lists_them(self):
        self.net.add(LEGACY_LIST, response(body=legacy_page(legacy_result("1", "Acme Hardware"),
                                                            legacy_result("2", "Beta Bakery"))))
        with self.assertRaisesRegex(ValueError, "Beta Bakery"):
            SyncFreedomQuickBooks(credentials=self.credentials)

    def test_no_companies_connected(self):
        self.net.add(LEGACY_LIST, response(body=legacy_page()))
        with self.assertRaisesRegex(CompanyNotFoundError, "https://syncfreedom.com/app/companies/"):
            SyncFreedomQuickBooks(credentials=self.credentials)

    def test_same_name_twice_names_both_realm_ids(self):
        self.net.add(LEGACY_LIST, response(body=legacy_page(legacy_result("111", "Acme"), legacy_result("222", "ACME "))))
        with self.assertRaises(AmbiguousCompanyError) as caught:
            SyncFreedomQuickBooks(company_name="Acme", credentials=self.credentials)
        self.assertEqual(str(caught.exception),
                         '2 companies are named "Acme" (realm IDs 111, 222). Pass company_id instead.')
        self.assertIsInstance(caught.exception, ValueError)
        self.assertEqual(self.net.calls_to(query_url()), [])

    def test_name_not_found_suggests_reconnecting(self):
        self.net.add(LEGACY_LIST, response(body=legacy_page(legacy_result("1", "Beta Bakery"))))
        with self.assertRaisesRegex(CompanyNotFoundError,
                                    "may need reconnecting at https://syncfreedom.com/app/companies/"):
            SyncFreedomQuickBooks(company_name="Acme", credentials=self.credentials)

    def test_only_connected_company_is_chosen_over_one_needing_reconnection(self):
        self.net.add(V1_LIST, response(body={"companies": [
            {"realm_id": "2", "name": "Old Books", "status": "needs_reauth"},
            {"realm_id": REALM, "name": "Acme Hardware", "status": "connected"},
        ]}))
        self.net.add(TOKEN, response(body=v1_token()))
        self.assertEqual(SyncFreedomQuickBooks(api_key="sf_live_abc").company_id, REALM)


class RetryTests(SyncFreedomTestCase):
    def test_intuit_unavailable_is_retried_after_retry_after(self):
        self.net.add(LEGACY_ONE,
                     response(503, {"detail": "Intuit is down"}, headers={"Retry-After": "60"}),
                     response(body=legacy_page(legacy_result())))
        self.assertEqual(SyncFreedomAPI(self.credentials).get_token(REALM)["access_token"], "access-1")
        self.assertEqual(self.net.sleeps, [60])

    def test_network_errors_are_retried_with_backoff(self):
        self.net.add(LEGACY_ONE,
                     requests.ConnectionError("reset"),
                     requests.Timeout("slow"),
                     response(502, text="Bad Gateway"),
                     response(body=legacy_page(legacy_result())))
        self.assertEqual(SyncFreedomAPI(self.credentials).get_token(REALM)["access_token"], "access-1")
        self.assertEqual(self.net.sleeps, [2, 4, 8])

    def test_retries_give_up_with_the_real_error(self):
        self.net.add(LEGACY_ONE, response(503, {"detail": "Intuit is down"}, headers={"Retry-After": "60"}))
        with self.assertRaises(IntuitUnavailableError):
            SyncFreedomAPI(self.credentials, retries=2).get_token(REALM)
        self.assertEqual(self.net.sleeps, [60, 60])

        self.net.reset()
        self.net.add(LEGACY_ONE, requests.ConnectionError("down"))
        with self.assertRaises(requests.ConnectionError):
            SyncFreedomAPI(self.credentials, retries=0).get_token(REALM)

    def test_retry_after_as_an_http_date(self):
        fixed_now = dt.datetime(2026, 11, 28, 12, 0, 0, tzinfo=dt.timezone.utc)
        later = format_datetime(fixed_now + dt.timedelta(seconds=60), usegmt=True)  # "Sat, 28 Nov 2026 12:01:00 GMT"
        self.net.add(LEGACY_ONE, response(503, {"detail": "x"}, headers={"Retry-After": later}),
                     response(body=legacy_page(legacy_result())))
        with mock.patch.object(client_module, "_now", lambda: fixed_now):
            SyncFreedomAPI(self.credentials).get_token(REALM)
        self.assertEqual(self.net.sleeps, [60])

    def test_retry_after_values(self):
        cases = [("120", 120), (" 7 ", 7), ("-5", 0), ("Thu, 01 Jan 1970 00:00:00 GMT", 0), ("soon", None),
                 ("", None), (None, None)]
        for header, expected in cases:
            with self.subTest(header=header):
                self.assertEqual(_retry_after(header), expected)

    def test_long_retry_after_is_capped(self):
        self.net.add(LEGACY_ONE, response(503, {"detail": "x"}, headers={"Retry-After": "3600"}),
                     response(body=legacy_page(legacy_result())))
        SyncFreedomAPI(self.credentials).get_token(REALM)
        self.assertEqual(self.net.sleeps, [120])

    def test_password_lockout_is_not_retried(self):
        self.net.add(LEGACY_ONE, response(429, {"detail": "locked"}, headers={"Retry-After": "900"}))
        with self.assertRaises(RateLimitedError):
            SyncFreedomAPI(self.credentials).get_token(REALM)
        self.assertEqual(self.net.sleeps, [])
        self.assertEqual(len(self.net.calls), 1)

    def test_renewal_mid_job_rides_out_an_outage(self):
        self.net.add(LEGACY_ONE,
                     response(body=legacy_page(legacy_result(token="access-old", seconds=120))),
                     response(503, {"detail": "Intuit is down"}, headers={"Retry-After": "30"}),
                     response(body=legacy_page(legacy_result(token="access-new"))))
        self.net.add(query_url(), response(body=CUSTOMERS))

        qb = SyncFreedomQuickBooks(company_id=REALM, credentials=self.credentials)
        Customer.all(qb=qb)
        self.assertEqual(self.net.calls_to(query_url())[0].headers["Authorization"], "Bearer access-new")
        self.assertEqual(self.net.sleeps, [30])
