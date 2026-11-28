import configparser

from syncfreedom import CompanyNotFoundError, SyncFreedomError, SyncFreedomQBOConnection, SyncFreedomQBOConnections

from .support import LEGACY_LIST, LEGACY_ONE, REALM, V1_LIST, SyncFreedomTestCase, legacy_page, legacy_result, \
    response, v1_token


class ConnectionTests(SyncFreedomTestCase):
    def test_single_connection_keeps_the_1_0_attributes(self):
        self.net.add(LEGACY_ONE, response(body=legacy_page(legacy_result())))
        connection = SyncFreedomQBOConnection(REALM, self.credentials)

        self.assertEqual(connection.realm_id, REALM)
        self.assertEqual(connection.company_id, REALM)
        self.assertEqual(connection.qbo_company_name, "Acme Hardware")
        self.assertEqual(connection.last_refresh_dt, "2026-11-28T15:00:00Z")
        self.assertEqual(connection.access_token, "access-1")
        self.assertEqual(connection.refresh_token, "managed-by-syncfreedom")
        self.assertEqual(connection.access_token_expires_in_seconds, 3600)
        self.assertEqual(connection.x_refresh_token_expires_in_seconds, 8640000)
        self.assertFalse(connection.needs_renewal())
        self.assertNotIn("access-1", repr(connection))

    def test_config_section_works_as_credentials(self):
        config = configparser.ConfigParser()
        config.read_string("[SYNCFREEDOM_CREDENTIALS]\nusername = bookkeeper@example.com\npassword = secret\n")
        self.net.add(LEGACY_ONE, response(body=legacy_page(legacy_result())))
        self.assertEqual(SyncFreedomQBOConnection(REALM, config["SYNCFREEDOM_CREDENTIALS"]).access_token, "access-1")

    def test_connection_from_dict_alone_cannot_renew(self):
        connection = SyncFreedomQBOConnection(REALM, qbo_connection_dict=legacy_result())
        self.assertEqual(connection.access_token, "access-1")
        self.assertFalse(connection.can_renew)
        with self.assertRaises(SyncFreedomError):
            connection.renew()
        self.assertEqual(self.net.calls, [])


class ConnectionListTests(SyncFreedomTestCase):
    def test_list_and_look_up(self):
        self.net.add(LEGACY_LIST, response(body=legacy_page(
            legacy_result("1", "Acme Hardware"), legacy_result("2", "Beta Bakery"))))
        connections = SyncFreedomQBOConnections(self.credentials)

        self.assertEqual(len(connections), 2)
        self.assertEqual(connections.company_name_list, ["Acme Hardware", "Beta Bakery"])
        self.assertEqual(connections.get_from_company_name(" acme hardware ").realm_id, "1")
        self.assertEqual(connections.get_by_company_name("Beta Bakery").realm_id, "2")
        self.assertEqual(connections.get_from_realm_id(2).qbo_company_name, "Beta Bakery")
        with self.assertRaises(CompanyNotFoundError):
            connections.get_from_company_name("Nope")
        with self.assertRaises(ValueError):
            connections.get_from_realm_id("3")

    def test_api_key_list_gets_a_token_only_when_needed(self):
        self.net.add(V1_LIST, response(body={"companies": [
            {"realm_id": REALM, "name": "Acme Hardware", "status": "connected"},
            {"realm_id": "2", "name": "Beta Bakery", "status": "connected"},
        ]}))
        token_url = V1_LIST + "{0}/token/".format(REALM)
        self.net.add(token_url, response(body=v1_token()))

        connections = SyncFreedomQBOConnections(api_key="sf_live_abc")
        acme = connections.get_from_company_name("Acme Hardware")
        self.assertEqual(self.net.calls_to(token_url), [])

        self.assertEqual(acme.access_token, "access-1")
        self.assertEqual(len(self.net.calls_to(token_url)), 1)
        self.assertEqual(acme.minorversion, 75)
