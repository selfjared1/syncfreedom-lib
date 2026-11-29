"""python-quickbooks objects outside the MCP catalog that the proxy allows for scripts: what goes over the wire for
each, checked against the contract's permission table. These go through requests' own request preparation (only the
transport adapter is replaced), so the URL and body are exactly what SyncFreedom would receive."""

import json
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import requests
from quickbooks.objects.exchangerate import ExchangeRate
from quickbooks.objects.recurringtransaction import RecurringInvoice, RecurringTransaction
from quickbooks.objects.taxservice import TaxRateDetails, TaxService

from .support import KEY, REAL_SESSION_REQUEST, SyncFreedomTestCase, proxy, response

RECURRING_TYPES = {"Bill", "CreditMemo", "Deposit", "Estimate", "Invoice", "JournalEntry", "Purchase", "PurchaseOrder",
                   "RefundReceipt", "SalesReceipt", "Transfer", "VendorCredit"}


class ScriptEntityTests(SyncFreedomTestCase):
    def setUp(self):
        super().setUp()
        self.patch(mock.patch.object(requests.Session, "request", REAL_SESSION_REQUEST))
        self.sent = []
        self.answer = {}

        def send(adapter, request, **kwargs):
            self.sent.append(request)
            return response(body=self.answer)

        self.patch(mock.patch.object(requests.adapters.HTTPAdapter, "send", send))

    def request(self, body=True):
        """(method, URL without its query, query as a dict, JSON body or None) of the one request sent."""
        self.assertEqual(len(self.sent), 1)
        request = self.sent[0]
        self.assertEqual(request.headers["Authorization"], "Bearer " + KEY)
        parts = urlsplit(request.url)
        sent = request.body.decode("utf-8") if isinstance(request.body, bytes) else request.body
        return request.method, parts._replace(query="").geturl(), parse_qs(parts.query), \
            json.loads(sent) if body else None

    def test_tax_service_posts_to_taxservice_taxcode_with_no_query_string(self):
        self.answer = {"TaxCode": "County", "TaxCodeId": "5", "TaxRateDetails": []}
        tax = TaxService()
        tax.TaxCode = "County"
        detail = TaxRateDetails()
        detail.TaxRateName, detail.RateValue, detail.TaxAgencyId = "County rate", 2, "1"
        tax.TaxRateDetails = [detail]
        tax.save(qb=self.qb())

        method, url, query, body = self.request()
        self.assertEqual((method, url), ("POST", proxy("taxservice/taxcode")))
        self.assertEqual(query, {}, "with no minorversion set, python-quickbooks sends no query string")
        self.assertEqual(body["TaxCode"], "County")
        self.assertEqual(body["TaxRateDetails"][0]["TaxRateName"], "County rate")

    def test_tax_service_with_minorversion_and_requestid(self):
        # The proxy accepts these two, and only these, in taxservice/taxcode's query string.
        self.answer = {"TaxCode": "County", "TaxCodeId": "5"}
        body = json.dumps({"TaxCode": "County", "TaxRateDetails": []})
        self.qb(minorversion=75).create_object("TaxService/Taxcode", body, request_id="tax-1")

        method, url, query, sent = self.request()
        self.assertEqual((method, url), ("POST", proxy("taxservice/taxcode")))
        self.assertEqual(query, {"minorversion": ["75"], "requestid": ["tax-1"]})
        self.assertEqual(sent["TaxCode"], "County")

    def test_any_report_by_name_as_written(self):
        self.answer = {"Header": {"ReportName": "TransactionListWithSplits"}, "Rows": {}}
        result = self.qb().get_report("TransactionListWithSplits", {"start_date": "2026-11-01",
                                                                    "end_date": "2026-11-28"})
        self.assertEqual(result["Header"]["ReportName"], "TransactionListWithSplits")

        method, url, query, _ = self.request(body=False)
        self.assertEqual((method, url), ("GET", proxy("reports/TransactionListWithSplits")))
        self.assertEqual(query, {"start_date": ["2026-11-01"], "end_date": ["2026-11-28"]})

    def test_recurring_transaction_body_holds_one_transaction_under_its_type(self):
        self.answer = {"RecurringTransaction": {"Invoice": {"Id": "9"}}}
        recurring = RecurringTransaction()
        recurring.Invoice = RecurringInvoice()
        recurring.save(qb=self.qb())

        method, url, query, body = self.request()
        self.assertEqual((method, url, query), ("POST", proxy("recurringtransaction"), {}))
        self.assertEqual(list(body), ["Invoice"])
        self.assertIn(next(iter(body)), RECURRING_TYPES)
        self.assertIsInstance(body["Invoice"], dict)
        self.assertNotIn("Id", body["Invoice"], "no inner Id: the proxy counts it as a create")
        miscased = [key for key in body["Invoice"] if key.lower() in ("id", "active") and key not in ("Id", "Active")]
        self.assertEqual(miscased, [], "the proxy refuses Id or Active spelled in another case")

    def test_recurring_transaction_update_and_delete(self):
        recurring = RecurringTransaction()
        recurring.Invoice = RecurringInvoice()
        recurring.Invoice.Id, recurring.Invoice.SyncToken = "9", "0"

        self.answer = {"RecurringTransaction": {"Invoice": {"Id": "9"}}}
        recurring.save(qb=self.qb())
        _, url, query, body = self.request()
        self.assertEqual((url, query), (proxy("recurringtransaction"), {}))
        self.assertEqual((list(body), body["Invoice"]["Id"]), (["Invoice"], "9"), "the inner Id makes it an update")

        self.sent.clear()
        recurring.delete(qb=self.qb())
        _, url, query, body = self.request()
        self.assertEqual((url, query), (proxy("recurringtransaction"), {"operation": ["delete"]}))
        self.assertEqual(list(body), ["Invoice"])

    def test_exchange_rate_posts_to_exchangerate(self):
        self.answer = {"ExchangeRate": {"SourceCurrencyCode": "EUR", "Rate": 1.1}}
        rate = ExchangeRate()
        rate.SourceCurrencyCode, rate.TargetCurrencyCode, rate.Rate, rate.AsOfDate = "EUR", "USD", 1.1, "2026-11-28"
        rate.save(qb=self.qb())

        method, url, query, body = self.request()
        self.assertEqual((method, url, query), ("POST", proxy("exchangerate"), {}))
        self.assertEqual((body["SourceCurrencyCode"], body["Rate"]), ("EUR", 1.1))
