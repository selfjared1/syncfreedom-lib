"""Calls the real SyncFreedom proxy and QuickBooks. Skipped unless these environment variables are set:

SYNCFREEDOM_LIVE_TESTS=1        the opt-in, so a key set for your own scripts never runs these by accident
SYNCFREEDOM_API_KEY             an API key with at least the Read permission
SYNCFREEDOM_LIVE_REALM_ID       optional: the company to use (else the account's first connected company)
SYNCFREEDOM_LIVE_READ_ONLY_KEY  optional: a key with Read only, for the refused create (else SYNCFREEDOM_API_KEY)
SYNCFREEDOM_URL                 optional, e.g. http://127.0.0.1:8000 for a local server

Each run uses about four reads, which count toward the company's included reads. Nothing is written: the create is
sent with an empty body, which SyncFreedom refuses for a read-only key and QuickBooks rejects for any other.

    python -m unittest tests.test_live -v
"""

import os
import unittest
from decimal import Decimal

from quickbooks import exceptions as qb_exceptions
from quickbooks.objects.account import Account
from quickbooks.objects.company_info import CompanyInfo
from quickbooks.objects.invoice import Invoice

from syncfreedom import PermissionDeniedError, SyncFreedomQBOConnections, SyncFreedomQuickBooks

LIVE = os.environ.get("SYNCFREEDOM_LIVE_TESTS") == "1"
KEY = os.environ.get("SYNCFREEDOM_API_KEY")
READ_ONLY_KEY = os.environ.get("SYNCFREEDOM_LIVE_READ_ONLY_KEY") or KEY
REALM = None


@unittest.skipUnless(LIVE and KEY, "set SYNCFREEDOM_LIVE_TESTS=1 and SYNCFREEDOM_API_KEY")
class LiveTests(unittest.TestCase):
    """Uses the package's own sign-in search, so the environment variables above are all it needs."""

    @classmethod
    def setUpClass(cls):
        global REALM
        REALM = os.environ.get("SYNCFREEDOM_LIVE_REALM_ID")
        if not REALM:
            connected = [c for c in SyncFreedomQBOConnections() if c.status == "connected"]
            if not connected:
                raise unittest.SkipTest("no connected company under this account")
            REALM = connected[0].realm_id

    def test_1_company_is_listed_with_usage(self):
        connections = SyncFreedomQBOConnections()
        company = connections.get_from_realm_id(REALM)
        self.assertIn(company.status, ("connected", "needs_reauth"))
        self.assertIsInstance(company.sandbox, bool)
        for field in ("reads_this_month", "included_left", "paid_reads_this_month"):
            self.assertIsInstance(getattr(company, field), int, field)
        self.assertIsInstance(company.monthly_budget_cents, (int, type(None)))
        self.assertIsInstance(connections.credit_balance_mills, int)
        self.assertEqual(connections.credit_balance, Decimal(connections.credit_balance_mills) / 1000)

    def test_2_read_a_company(self):
        qb = SyncFreedomQuickBooks(company_id=REALM)
        info = CompanyInfo.get(REALM, qb=qb)
        self.assertTrue(info.CompanyName)

    def test_3_query(self):
        qb = SyncFreedomQuickBooks(company_id=REALM)
        self.assertIsInstance(Account.all(qb=qb, max_results=1), list)

    def test_4_pdf(self):
        qb = SyncFreedomQuickBooks(company_id=REALM)
        invoices = Invoice.all(qb=qb, max_results=1)
        if not invoices:
            self.skipTest("the company has no invoices")
        self.assertTrue(invoices[0].download_pdf(qb=qb).startswith(b"%PDF"))

    def test_5_read_only_key_cannot_create(self):
        qb = SyncFreedomQuickBooks(company_id=REALM, api_key=READ_ONLY_KEY)
        try:
            qb.create_object("Customer", "{}")
        except PermissionDeniedError as exc:
            self.assertEqual(exc.status_code, 403)
            self.assertEqual(exc.error, "insufficient_scope")
            self.assertEqual(exc.missing_permissions, ["qbo:create"])
        except qb_exceptions.QuickbooksException:
            self.skipTest("this key can create; set SYNCFREEDOM_LIVE_READ_ONLY_KEY to a read-only key")
        else:
            self.fail("QuickBooks accepted an empty customer")
