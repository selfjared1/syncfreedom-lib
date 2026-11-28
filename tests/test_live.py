"""Calls the real SyncFreedom proxy and QuickBooks. Skipped unless these environment variables are set:

SYNCFREEDOM_LIVE_REALM_ID   a company connected under the account
SYNCFREEDOM_API_KEY         an API key with at least the Read permission
SYNCFREEDOM_URL             optional, e.g. http://127.0.0.1:8000 for a local server

Each run uses a few reads, which count toward the company's included reads.
"""

import os
import unittest
from decimal import Decimal

from quickbooks.objects.account import Account

from syncfreedom import SyncFreedomQBOConnections, SyncFreedomQuickBooks

REALM = os.environ.get("SYNCFREEDOM_LIVE_REALM_ID")
KEY = os.environ.get("SYNCFREEDOM_API_KEY")


@unittest.skipUnless(REALM and KEY, "set SYNCFREEDOM_LIVE_REALM_ID and SYNCFREEDOM_API_KEY")
class LiveTests(unittest.TestCase):
    """Uses the package's own sign-in search, so the environment variables above are all it needs."""

    def test_live_company_is_listed_with_usage(self):
        connections = SyncFreedomQBOConnections()
        company = connections.get_from_realm_id(REALM)
        self.assertIn(company.status, ("connected", "needs_reauth"))
        self.assertIsInstance(company.reads_this_month, int)
        self.assertIsInstance(company.included_left, int)
        self.assertIsInstance(connections.credit_balance, (Decimal, type(None)))

    def test_live_query_through_the_proxy(self):
        qb = SyncFreedomQuickBooks(company_id=REALM)
        self.assertIsInstance(Account.all(qb=qb, max_results=1), list)
