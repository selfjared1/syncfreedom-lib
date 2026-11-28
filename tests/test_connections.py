"""The company list, choosing a company, and what 2.0 removed."""

from decimal import Decimal

from quickbooks.objects.customer import Customer

from syncfreedom import (
    AmbiguousCompanyError,
    CompanyNotFoundError,
    SyncFreedomAPI,
    SyncFreedomQBOConnection,
    SyncFreedomQBOConnections,
    SyncFreedomQuickBooks,
)

from .support import COMPANIES, CUSTOMERS, KEY, OTHER_REALM, REALM, SyncFreedomTestCase, company, company_list, \
    proxy, response


class CompanyListTests(SyncFreedomTestCase):
    def test_list_with_usage(self):
        self.net.add(COMPANIES, company_list(company(), company(OTHER_REALM, "Beta Bakery", "needs_reauth", True, 0,
                                                                400, 0), credit_balance="23.49"))
        connections = SyncFreedomQBOConnections(api_key=KEY)

        self.assertEqual(self.net.calls[0].headers["Authorization"], "Bearer " + KEY)
        self.assertEqual(len(connections), 2)
        self.assertEqual(connections.credit_balance, Decimal("23.49"))
        self.assertEqual(connections.company_name_list, ["Acme Hardware", "Beta Bakery"])
        acme = connections.get_from_realm_id(REALM)
        self.assertEqual((acme.realm_id, acme.company_id, acme.qbo_company_name, acme.status, acme.sandbox),
                         (REALM, REALM, "Acme Hardware", "connected", False))
        self.assertEqual((acme.reads_this_month, acme.included_left, acme.paid_reads_this_month), (312, 88, 0))
        beta = connections.get_from_company_name(" beta bakery ")
        self.assertEqual((beta.status, beta.sandbox), ("needs_reauth", True))
        self.assertEqual(connections.get_by_company_name("Acme Hardware"), acme)

    def test_missing_credit_balance_and_companies(self):
        for body in ({"credit_balance": None, "companies": []}, {"companies": None}, {}):
            with self.subTest(body=body):
                self.net.reset()
                self.net.add(COMPANIES, response(body=body))
                connections = SyncFreedomQBOConnections(api_key=KEY)
                self.assertIsNone(connections.credit_balance)
                self.assertEqual(len(connections), 0)

    def test_credentials_attribute_is_kept_from_1x(self):
        self.net.add(COMPANIES, company_list(company()))
        credentials = {"api_key": KEY}
        connections = SyncFreedomQBOConnections(credentials)
        self.assertIs(connections.credentials, credentials)
        self.assertIsNone(connections.get_from_realm_id(REALM).credentials)
        self.assertIs(SyncFreedomQBOConnection(REALM, credentials).credentials, credentials)

    def test_lookups_that_fail(self):
        self.net.add(COMPANIES, company_list(company("111", "Acme"), company("222", "ACME ")))
        connections = SyncFreedomQBOConnections(api_key=KEY)
        with self.assertRaises(AmbiguousCompanyError) as caught:
            connections.get_from_company_name("Acme")
        self.assertEqual(str(caught.exception),
                         '2 companies are named "Acme" (realm IDs 111, 222). Pass company_id instead.')
        with self.assertRaisesRegex(CompanyNotFoundError, "may need reconnecting at https://syncfreedom.com/app/"):
            connections.get_from_company_name("Nope")
        with self.assertRaises(ValueError):
            connections.get_from_realm_id("3")

    def test_single_connection_by_realm_id(self):
        self.net.add(COMPANIES, company_list(company(), company(OTHER_REALM, "Beta Bakery")))
        connection = SyncFreedomQBOConnection(OTHER_REALM, api_key=KEY)
        self.assertEqual((connection.qbo_company_name, connection.included_left), ("Beta Bakery", 88))
        self.assertIn("Beta Bakery", repr(connection))
        with self.assertRaises(CompanyNotFoundError):
            SyncFreedomQBOConnection("3", api_key=KEY)


class ChoosingTheCompanyTests(SyncFreedomTestCase):
    def test_realm_id_needs_no_list(self):
        self.net.add(proxy("query"), response(body=CUSTOMERS))
        qb = SyncFreedomQuickBooks(company_id=int(REALM), api_key=KEY)
        Customer.all(qb=qb)
        self.assertEqual(qb.company_id, REALM)
        self.assertEqual(self.net.calls_to(COMPANIES), [])

    def test_connection_details_are_fetched_on_first_use(self):
        self.net.add(COMPANIES, company_list(company(sandbox=True)))
        qb = SyncFreedomQuickBooks(company_id=REALM, api_key=KEY)
        self.assertIsNone(qb.sandbox)
        self.assertEqual((qb.connection.sandbox, qb.connection.reads_this_month), (True, 312))
        qb.connection  # noqa: B018  (cached)
        self.assertEqual(len(self.net.calls_to(COMPANIES)), 1)

    def test_the_only_connected_company_needs_no_id(self):
        self.net.add(COMPANIES, company_list(company(OTHER_REALM, "Old Books", "needs_reauth"), company(sandbox=True)))
        self.net.add(proxy("query"), response(body=CUSTOMERS))
        qb = SyncFreedomQuickBooks(api_key=KEY)
        Customer.all(qb=qb)
        self.assertEqual((qb.company_id, qb.sandbox), (REALM, True))

    def test_company_by_name(self):
        self.net.add(COMPANIES, company_list(company(OTHER_REALM, "Beta Bakery"), company()))
        self.assertEqual(SyncFreedomQuickBooks(company_name="acme hardware", api_key=KEY).company_id, REALM)

    def test_several_or_no_connected_companies(self):
        self.net.add(COMPANIES, company_list(company("1", "Acme Hardware"), company("2", "Beta Bakery")))
        with self.assertRaisesRegex(ValueError, "Beta Bakery' \\(2\\)"):
            SyncFreedomQuickBooks(api_key=KEY)
        self.net.reset()
        self.net.add(COMPANIES, company_list())
        with self.assertRaisesRegex(CompanyNotFoundError, "https://syncfreedom.com/app/companies/"):
            SyncFreedomQuickBooks(api_key=KEY)

    def test_from_connection_reuses_the_sign_in(self):
        self.net.add(COMPANIES, company_list(company()))
        self.net.add(proxy("query"), response(body=CUSTOMERS))
        connection = SyncFreedomQBOConnections(api_key=KEY).get_from_realm_id(REALM)
        qb = SyncFreedomQuickBooks.from_connection(connection)
        Customer.all(qb=qb)
        self.assertIs(qb.connection, connection)
        self.assertEqual(self.net.calls[-1].headers["Authorization"], "Bearer " + KEY)

    def test_sign_in_arguments_with_connection_are_refused(self):
        self.net.add(COMPANIES, company_list(company()))
        connection = SyncFreedomQBOConnections(api_key=KEY).get_from_realm_id(REALM)
        extras = [{"credentials": {"api_key": "sf_live_x"}}, {"api_key": "sf_live_x"},
                  {"base_url": "http://127.0.0.1:8000"}, {"retries": 0}, {"timeout": 5}, {"company_name": "Acme"}]
        for extra in extras:
            with self.subTest(extra=extra):
                with self.assertRaisesRegex(ValueError, "connection="):
                    SyncFreedomQuickBooks.from_connection(connection, **extra)
        with self.assertRaisesRegex(ValueError, "does not match"):
            SyncFreedomQuickBooks(company_id="3", connection=connection)


class RemovedIn2Tests(SyncFreedomTestCase):
    def test_removed_connection_attributes_name_their_replacement(self):
        self.net.add(COMPANIES, company_list(company()))
        connection = SyncFreedomQBOConnections(api_key=KEY).get_from_realm_id(REALM)
        for name in ("access_token", "refresh_token", "expires_at", "renew", "needs_renewal", "can_renew",
                     "last_refresh_dt", "base_url", "minorversion"):
            with self.subTest(name=name):
                with self.assertRaisesRegex(AttributeError, "syncfreedom 2.0"):
                    getattr(connection, name)
        with self.assertRaisesRegex(AttributeError, "has no attribute 'nonsense'"):
            connection.nonsense  # noqa: B018
        self.assertFalse(hasattr(connection, "access_token"))

    def test_removed_client_attributes_and_arguments(self):
        qb = SyncFreedomQuickBooks(company_id=REALM, api_key=KEY)
        for name in ("renew_token", "refresh_token"):
            with self.subTest(name=name):
                with self.assertRaisesRegex(AttributeError, "no longer hands out QuickBooks tokens"):
                    getattr(qb, name)
        removed_arguments = [
            dict(sandbox=True),
            dict(sandbox=False),
            dict(auth_client=object()),
            dict(refresh_token="x"),
        ]
        for arguments in removed_arguments:
            with self.subTest(arguments=list(arguments)):
                with self.assertRaisesRegex(TypeError, "removed in syncfreedom 2.0"):
                    SyncFreedomQuickBooks(company_id=REALM, api_key=KEY, **arguments)
        with self.assertRaisesRegex(TypeError, "removed in syncfreedom 2.0"):
            SyncFreedomQBOConnection(REALM, qbo_connection_dict={"access_token": "x"})
        api = SyncFreedomAPI(api_key=KEY)
        for name in ("get_token", "uses_api_key"):
            with self.subTest(name=name):
                with self.assertRaisesRegex(AttributeError, "syncfreedom 2.0"):
                    getattr(api, name)
        self.assertNotIn(KEY, repr(api))
        self.assertEqual(self.net.calls, [])

    def test_removed_names_say_what_replaced_them(self):
        for statement in ("from syncfreedom import SyncFreedomAuthClient",
                          "from syncfreedom import Environments",
                          "from syncfreedom.client import SyncFreedomAuthClient",
                          "from syncfreedom.session import SyncFreedomOAuth2Session"):
            with self.subTest(statement=statement):
                with self.assertRaisesRegex(ImportError, "syncfreedom 2.0"):
                    exec(statement, {})
