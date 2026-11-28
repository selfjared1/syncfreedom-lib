"""Calls the real SyncFreedom server and QuickBooks. Skipped unless these environment variables are set:

SYNCFREEDOM_LIVE_REALM_ID   a company connected under the account
SYNCFREEDOM_API_KEY         or SYNCFREEDOM_USERNAME and SYNCFREEDOM_PASSWORD
SYNCFREEDOM_URL             optional, e.g. http://127.0.0.1:8000 for a local server
"""

import os
import unittest

from quickbooks.objects.account import Account

from syncfreedom import SyncFreedomQBOConnections, SyncFreedomQuickBooks

REALM = os.environ.get("SYNCFREEDOM_LIVE_REALM_ID")
SIGNED_IN = bool(os.environ.get("SYNCFREEDOM_API_KEY")
                 or (os.environ.get("SYNCFREEDOM_USERNAME") and os.environ.get("SYNCFREEDOM_PASSWORD")))


@unittest.skipUnless(REALM and SIGNED_IN, "set SYNCFREEDOM_LIVE_REALM_ID and an API key or username and password")
class LiveTests(unittest.TestCase):
    """Uses the package's own sign-in search, so the environment variables above are all it needs."""

    def test_live_company_is_listed(self):
        self.assertIn(REALM, [c.realm_id for c in SyncFreedomQBOConnections()])

    def test_live_query(self):
        qb = SyncFreedomQuickBooks(company_id=REALM)
        self.assertIsInstance(Account.all(qb=qb, max_results=1), list)
