"""Finding the API key on its own, reading config files safely, and refusing password sign-in."""

import os

from syncfreedom import SyncFreedomAPI, SyncFreedomQBOConnections, SyncFreedomQuickBooks

from .support import API_KEY_INI, COMPANIES, PASSWORD_INI, SECRET, SyncFreedomTestCase, company, company_list

OTHER_ACCOUNT_INI = "[SYNCFREEDOM_CREDENTIALS]\napi_key = sf_live_other\n"


class FindingTheKeyTests(SyncFreedomTestCase):
    def test_config_ini_in_the_working_folder(self):
        path = self.write(self.work / "config.ini", API_KEY_INI)
        api = SyncFreedomAPI()
        self.assertEqual(api._authorization, "Bearer sf_live_file")
        self.assertEqual(api.credentials_source, str(path))

    def test_syncfreedom_ini_in_the_home_folder(self):
        self.write(self.home / ".syncfreedom.ini", API_KEY_INI)
        api = SyncFreedomAPI()
        self.assertEqual(api._authorization, "Bearer sf_live_file")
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

    def test_credentials_can_be_a_file_path_or_a_dict(self):
        path = self.write(self.work / "mine.ini", API_KEY_INI)
        self.assertEqual(SyncFreedomAPI(str(path))._authorization, "Bearer sf_live_file")
        self.assertEqual(SyncFreedomAPI({"api_key": " sf_live_dict "})._authorization, "Bearer sf_live_dict")
        with self.assertRaises(ValueError):
            SyncFreedomAPI(str(self.work / "missing.ini"))

    def test_environment_variable_comes_before_files(self):
        self.write(self.work / "config.ini", API_KEY_INI)
        os.environ["SYNCFREEDOM_API_KEY"] = "sf_live_env"
        self.assertEqual(SyncFreedomAPI()._authorization, "Bearer sf_live_env")

    def test_server_precedence(self):
        self.write(self.work / "config.ini", API_KEY_INI + "base_url = http://127.0.0.1:8000/\n")
        self.assertEqual(SyncFreedomAPI().base_url, "http://127.0.0.1:8000")
        self.assertEqual(SyncFreedomAPI().proxy_url, "http://127.0.0.1:8000/qbo/v3")
        os.environ["SYNCFREEDOM_URL"] = "http://localhost:9000"
        self.assertEqual(SyncFreedomAPI().base_url, "http://localhost:9000")
        self.assertEqual(SyncFreedomAPI(base_url="https://staging.example").base_url, "https://staging.example")

    def test_default_section_is_not_merged_into_the_credentials(self):
        self.write(self.work / "config.ini", "[DEFAULT]\nbase_url = http://other.example\npassword = dbpass\n"
                                             "[SYNCFREEDOM_CREDENTIALS]\napi_key = sf_live_file\n")
        api = SyncFreedomAPI()
        self.assertEqual(api.base_url, "https://syncfreedom.com")
        self.assertEqual(api._authorization, "Bearer sf_live_file")

    def test_no_key_anywhere_says_where_it_looked(self):
        with self.assertRaisesRegex(ValueError, "config.ini"):
            SyncFreedomAPI()
        with self.assertRaisesRegex(ValueError, "api_key"):
            SyncFreedomAPI({"base_url": "http://127.0.0.1:8000"})


class PasswordSignInEndedTests(SyncFreedomTestCase):
    def assert_password_sign_in_ended(self, make, where=None):
        with self.assertRaises(ValueError) as caught:
            make()
        message = str(caught.exception)
        self.assertIn("Password sign-in ended in syncfreedom 2.0", message)
        self.assertIn("https://syncfreedom.com/app/keys/", message)
        self.assertIn("api_key", message)
        for secret in ("100%secret", "pässword", "bookkeeper@example.com"):
            self.assertNotIn(secret, message)
        if where:
            self.assertIn(where, message)
        self.assertEqual(self.net.calls, [], "the password is never sent anywhere")

    def test_password_in_credentials(self):
        credentials = {"username": "bookkeeper@example.com", "password": "pässword"}
        self.assert_password_sign_in_ended(lambda: SyncFreedomAPI(credentials))
        self.assert_password_sign_in_ended(lambda: SyncFreedomQuickBooks(company_id="1", credentials=credentials))
        self.assert_password_sign_in_ended(lambda: SyncFreedomQBOConnections(credentials))

    def test_password_in_environment_variables(self):
        os.environ["SYNCFREEDOM_USERNAME"] = "bookkeeper@example.com"
        os.environ["SYNCFREEDOM_PASSWORD"] = "pässword"
        self.assert_password_sign_in_ended(SyncFreedomQuickBooks, where="SYNCFREEDOM_USERNAME")

    def test_password_in_a_config_file(self):
        path = self.write(self.work / "config.ini", PASSWORD_INI)
        self.assert_password_sign_in_ended(SyncFreedomQuickBooks, where=str(path))

    def test_a_later_key_does_not_take_over_from_an_earlier_password(self):
        os.environ["SYNCFREEDOM_USERNAME"] = "bookkeeper@example.com"
        os.environ["SYNCFREEDOM_PASSWORD"] = "pässword"
        self.write(self.home / ".syncfreedom.ini", OTHER_ACCOUNT_INI)
        self.assert_password_sign_in_ended(SyncFreedomAPI)

    def test_a_key_next_to_a_password_is_used(self):
        self.write(self.work / "config.ini", PASSWORD_INI + "api_key = sf_live_file\n")
        self.net.add(COMPANIES, company_list(company()))
        self.assertEqual(len(SyncFreedomQBOConnections()), 1)
        self.assertEqual(self.net.calls[0].headers["Authorization"], "Bearer sf_live_file")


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
        self.write(self.home / ".syncfreedom.ini", OTHER_ACCOUNT_INI)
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
        self.write(self.home / ".syncfreedom.ini", OTHER_ACCOUNT_INI)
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
        self.write(self.home / ".syncfreedom.ini", OTHER_ACCOUNT_INI)
        for header in ("[syncfreedom_credentials]", "[ SYNCFREEDOM_CREDENTIALS ]"):
            with self.subTest(header=header):
                self.write(self.work / "config.ini", "{0}\napi_key = {1}\n".format(header, SECRET))
                with self.assertRaisesRegex(ValueError, "named exactly") as caught:
                    SyncFreedomAPI()
                self.assertNotIn(SECRET, str(caught.exception))
