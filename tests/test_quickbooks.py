import sys
import warnings

from quickbooks.exceptions import AuthorizationException
from quickbooks.objects.customer import Customer

from syncfreedom import SyncFreedomAuthClient, SyncFreedomQBOConnection, SyncFreedomQBOConnections, SyncFreedomQuickBooks

from .support import CUSTOMERS, LEGACY_LIST, LEGACY_ONE, QBO, REALM, SANDBOX, SF, TOKEN, V1_LIST, \
    SyncFreedomTestCase, legacy_page, legacy_result, query_url, response, v1_token


class CustomAuthClient:
    environment = "production"
    client_id = None
    refresh_token = None

    def __init__(self, access_token=None):
        self.access_token = access_token

    def refresh(self, refresh_token=None):
        raise AssertionError("the custom auth client must not refresh with Intuit itself")


class QueryTests(SyncFreedomTestCase):
    def test_queries_quickbooks_with_the_syncfreedom_token(self):
        self.net.add(LEGACY_ONE, response(body=legacy_page(legacy_result())))
        self.net.add(query_url(), response(body=CUSTOMERS))

        qb = SyncFreedomQuickBooks(company_id=REALM, credentials=self.credentials)
        customers = Customer.all(qb=qb)

        self.assertEqual([customer.DisplayName for customer in customers], ["Ada"])
        call = self.net.calls_to(query_url())[0]
        self.assertEqual(call.headers["Authorization"], "Bearer access-1")
        self.assertEqual(call.params["minorversion"], 75)
        self.assertEqual(qb.company_id, REALM)
        self.assertFalse(qb.sandbox)

    def test_from_connection_reuses_the_listed_token(self):
        self.net.add(LEGACY_LIST, response(body=legacy_page(legacy_result())))
        self.net.add(query_url(), response(body=CUSTOMERS))

        company = SyncFreedomQBOConnections(self.credentials).get_from_company_name("Acme Hardware")
        qb = SyncFreedomQuickBooks.from_connection(company)
        Customer.all(qb=qb)

        self.assertEqual(self.net.calls_to(LEGACY_ONE), [])
        self.assertEqual(qb.company_id, REALM)

    def test_import_needs_neither_rauth_nor_future(self):
        import syncfreedom  # noqa: F401  (already imported; nothing in this suite imports rauth or future)

        self.assertFalse({"rauth", "future"} & set(sys.modules))


class EnvironmentTests(SyncFreedomTestCase):
    def test_api_key_takes_environment_and_minor_version_from_syncfreedom(self):
        self.net.add(TOKEN, response(body=v1_token(base_url=SANDBOX, minorversion=78)))
        self.net.add(query_url(SANDBOX), response(body=CUSTOMERS))

        qb = SyncFreedomQuickBooks(company_id=REALM, api_key="sf_live_abc")
        Customer.all(qb=qb)

        self.assertTrue(qb.sandbox)
        self.assertEqual(qb.minorversion, 78)
        self.assertEqual(self.net.calls_to(query_url(SANDBOX))[0].params["minorversion"], 78)

    def test_password_sign_in_uses_environment_and_minor_version_when_the_server_sends_them(self):
        self.net.add(LEGACY_ONE, response(body=legacy_page(dict(legacy_result(), base_url=SANDBOX, minorversion=78))))
        self.net.add(query_url(SANDBOX), response(body=CUSTOMERS))

        qb = SyncFreedomQuickBooks(company_id=REALM, credentials=self.credentials)
        Customer.all(qb=qb)

        self.assertTrue(qb.sandbox)
        self.assertEqual(qb.minorversion, 78)

    def test_explicit_minor_version_wins(self):
        self.net.add(TOKEN, response(body=v1_token(minorversion=75)))
        qb = SyncFreedomQuickBooks(company_id=REALM, api_key="sf_live_abc", minorversion=80)
        self.assertEqual(qb.minorversion, 80)

    def test_sandbox_flag_conflicting_with_syncfreedom_warns(self):
        self.net.add(TOKEN, response(body=v1_token(base_url=QBO)))
        with self.assertWarns(DeprecationWarning):
            qb = SyncFreedomQuickBooks(company_id=REALM, api_key="sf_live_abc", sandbox=True)
        self.assertFalse(qb.sandbox)

    def test_sandbox_flag_still_works_with_a_password(self):
        self.net.add(LEGACY_ONE, response(body=legacy_page(legacy_result())))
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            qb = SyncFreedomQuickBooks(company_id=REALM, credentials=self.credentials, sandbox=True)
        self.assertTrue(qb.sandbox)
        self.assertEqual(qb.api_url, SANDBOX + "/v3")

    def test_sandbox_company_from_an_api_key_list(self):
        self.net.add(V1_LIST, response(body={"companies": [
            {"realm_id": REALM, "name": "Acme Hardware", "status": "connected"}]}))
        self.net.add(TOKEN, response(body=v1_token(base_url=SANDBOX)))

        company = SyncFreedomQBOConnections(api_key="sf_live_abc").get_from_realm_id(REALM)
        qb = SyncFreedomQuickBooks.from_connection(company)

        self.assertTrue(qb.sandbox)
        self.assertEqual(qb.auth_client.environment, "sandbox")
        self.assertEqual(qb.api_url, SANDBOX + "/v3")


class RenewalTests(SyncFreedomTestCase):
    def test_token_close_to_expiry_is_renewed_before_the_request(self):
        self.net.add(LEGACY_ONE,
                     response(body=legacy_page(legacy_result(token="access-old", seconds=120))),
                     response(body=legacy_page(legacy_result(token="access-new", seconds=3600))))
        self.net.add(query_url(), response(body=CUSTOMERS))

        qb = SyncFreedomQuickBooks(company_id=REALM, credentials=self.credentials)
        Customer.all(qb=qb)
        Customer.all(qb=qb)

        self.assertEqual(len(self.net.calls_to(LEGACY_ONE)), 2, "renewed once, then the new token lasts")
        self.assertEqual([c.headers["Authorization"] for c in self.net.calls_to(query_url())],
                         ["Bearer access-new"] * 2)
        self.assertEqual(qb.auth_client.access_token, "access-new")

    def test_401_gets_a_new_token_and_retries_once(self):
        self.net.add(LEGACY_ONE,
                     response(body=legacy_page(legacy_result(token="access-old"))),
                     response(body=legacy_page(legacy_result(token="access-new"))))
        self.net.add(query_url(), response(401, text="unauthorized"), response(body=CUSTOMERS))

        qb = SyncFreedomQuickBooks(company_id=REALM, credentials=self.credentials)
        self.assertEqual([customer.DisplayName for customer in Customer.all(qb=qb)], ["Ada"])
        self.assertEqual([c.headers["Authorization"] for c in self.net.calls_to(query_url())],
                         ["Bearer access-old", "Bearer access-new"])

    def test_401_with_an_unchanged_token_is_not_retried(self):
        self.net.add(LEGACY_ONE, response(body=legacy_page(legacy_result())))
        self.net.add(query_url(), response(401, text="unauthorized"))

        qb = SyncFreedomQuickBooks(company_id=REALM, credentials=self.credentials)
        with self.assertRaises(AuthorizationException):
            Customer.all(qb=qb)
        self.assertEqual(len(self.net.calls_to(query_url())), 1)

    def test_auth_client_refresh_asks_syncfreedom_not_intuit(self):
        self.net.add(LEGACY_ONE,
                     response(body=legacy_page(legacy_result(token="access-old"))),
                     response(body=legacy_page(legacy_result(token="access-new"))))
        qb = SyncFreedomQuickBooks(company_id=REALM, credentials=self.credentials)
        qb.auth_client.refresh()
        self.assertEqual(qb.auth_client.access_token, "access-new")
        self.assertTrue(all(call.url.startswith(SF) for call in self.net.calls))

    def test_renewal_keeps_the_configured_session(self):
        self.net.add(LEGACY_ONE,
                     response(body=legacy_page(legacy_result(token="access-old"))),
                     response(body=legacy_page(legacy_result(token="access-new"))))
        self.net.add(query_url(), response(body=CUSTOMERS))

        qb = SyncFreedomQuickBooks(company_id=REALM, credentials=self.credentials)
        session = qb.session
        session.proxies = {"https": "http://proxy.example:8080"}
        session.verify = "C:/certs/company-ca.pem"
        self.assertTrue(qb.renew_token())
        Customer.all(qb=qb)

        self.assertIs(qb.session, session)
        self.assertEqual(session.proxies, {"https": "http://proxy.example:8080"})
        self.assertEqual(session.verify, "C:/certs/company-ca.pem")
        self.assertEqual(session.access_token, "access-new")
        self.assertEqual(self.net.calls_to(query_url())[0].headers["Authorization"], "Bearer access-new")


class SuppliedAuthClientTests(SyncFreedomTestCase):
    def test_custom_auth_client_gets_the_syncfreedom_token(self):
        for own_token in (None, "unrelated-token"):
            with self.subTest(own_token=own_token):
                self.net.reset()
                self.net.add(LEGACY_ONE,
                             response(body=legacy_page(legacy_result(token="access-old", seconds=120))),
                             response(body=legacy_page(legacy_result(token="access-new"))))
                self.net.add(query_url(), response(body=CUSTOMERS))

                auth_client = CustomAuthClient(own_token)
                qb = SyncFreedomQuickBooks(company_id=REALM, credentials=self.credentials, auth_client=auth_client)
                self.assertEqual(auth_client.access_token, "access-old")
                Customer.all(qb=qb)  # 2 minutes left, so it renews first

                self.assertEqual(auth_client.access_token, "access-new")
                self.assertEqual(self.net.calls_to(query_url())[0].headers["Authorization"], "Bearer access-new")

    def test_supplied_auth_client_whose_connection_cannot_renew(self):
        self.net.add(LEGACY_ONE,
                     response(body=legacy_page(legacy_result(token="access-old", seconds=120))),
                     response(body=legacy_page(legacy_result(token="access-new"))))
        self.net.add(query_url(), response(body=CUSTOMERS))

        dict_only = SyncFreedomQBOConnection(REALM, qbo_connection_dict=legacy_result(token="dict-token", seconds=120))
        auth_client = SyncFreedomAuthClient(dict_only)
        qb = SyncFreedomQuickBooks(company_id=REALM, credentials=self.credentials, auth_client=auth_client)
        Customer.all(qb=qb)

        self.assertEqual(auth_client.access_token, "access-new")
        self.assertEqual(self.net.calls_to(query_url())[0].headers["Authorization"], "Bearer access-new")

    def test_supplied_auth_client_with_its_own_connection_renews_once(self):
        self.net.add(LEGACY_ONE,
                     response(body=legacy_page(legacy_result(token="auth-old", seconds=120))),
                     response(body=legacy_page(legacy_result(token="access-old", seconds=120))),
                     response(body=legacy_page(legacy_result(token="access-new"))))
        self.net.add(query_url(), response(body=CUSTOMERS))

        auth_client = SyncFreedomAuthClient(SyncFreedomQBOConnection(REALM, self.credentials))
        qb = SyncFreedomQuickBooks(company_id=REALM, credentials=self.credentials, auth_client=auth_client)
        Customer.all(qb=qb)
        Customer.all(qb=qb)

        self.assertEqual(len(self.net.calls_to(LEGACY_ONE)), 3, "two connections fetched, then one renewal that lasts")
        self.assertEqual([c.headers["Authorization"] for c in self.net.calls_to(query_url())],
                         ["Bearer access-new"] * 2)
