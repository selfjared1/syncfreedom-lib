"""Every QuickBooks request goes through SyncFreedom's proxy: routing, refusals, pass-through and retries."""

import datetime as dt
import json
import os
import sys
from email.utils import format_datetime
from unittest import mock

import requests
from quickbooks import exceptions as qb_exceptions
from quickbooks.objects.customer import Customer
from quickbooks.objects.invoice import Invoice

import syncfreedom.client as client_module
from syncfreedom import (
    AuthenticationError,
    BadRequestError,
    BudgetReachedError,
    CompanyNotFoundError,
    InsufficientCreditsError,
    IntuitUnavailableError,
    NeedsReauthorizationError,
    PermissionDeniedError,
    RateLimitedError,
    RegulatedIndustryError,
    RequestTooLargeError,
    ServerBusyError,
    SubscriptionInactiveError,
    SyncFreedomError,
    SyncFreedomQBOConnections,
)
from syncfreedom.client import _retry_after

from .support import CUSTOMER, CUSTOMERS, FAULT, KEY, REAL_SESSION_REQUEST, REALM, SyncFreedomTestCase, proxy, \
    refusal, response

QUERY = proxy("query")
CUSTOMER_URL = proxy("customer")
NEW_CUSTOMER = json.dumps({"DisplayName": "Ada"})
NGINX_MESSAGE = ("SyncFreedom's proxy did not answer in time. A write may have been saved; retry it with the same "
                 "requestid.")


class RoutingTests(SyncFreedomTestCase):
    def test_query_goes_to_the_proxy_with_the_key(self):
        self.net.add(QUERY, response(body=CUSTOMERS))
        qb = self.qb()
        self.assertEqual(self.net.calls, [], "a client for a realm id sends nothing until the first request")

        self.assertEqual([c.DisplayName for c in Customer.all(qb=qb)], ["Ada"])

        call = self.net.calls[0]
        self.assertEqual((call.method, call.url), ("POST", QUERY))
        self.assertEqual(call.headers["Authorization"], "Bearer " + KEY)
        self.assertTrue(call.headers["User-Agent"].startswith("syncfreedom-python/2."))
        self.assertEqual(call.headers["Content-Type"], "application/text")
        self.assertIn("SELECT * FROM Customer", call.data)
        self.assertEqual(call.timeout, (client_module.CONNECT_TIMEOUT, client_module.PROXY_TIMEOUT))
        self.assertGreaterEqual(client_module.PROXY_TIMEOUT, 190, "SyncFreedom allows a proxied call 180 s")
        self.assertFalse(call.allow_redirects)
        self.assertEqual(qb.api_url, "https://syncfreedom.com/qbo/v3")

    def test_minor_version_is_left_to_syncfreedom_unless_given(self):
        self.net.add(QUERY, response(body=CUSTOMERS))
        Customer.all(qb=self.qb())
        Customer.all(qb=self.qb(minorversion=80))
        first, second = self.net.calls
        self.assertIsNone(first.params["minorversion"], "requests leaves out a None parameter")
        self.assertEqual(second.params["minorversion"], 80)

    def test_reads_by_id_and_reports(self):
        self.net.add(proxy("customer/1"), response(body=CUSTOMER))
        self.net.add(proxy("reports/ProfitAndLoss"), response(body={"Header": {"ReportName": "ProfitAndLoss"}}))
        qb = self.qb()
        self.assertEqual(Customer.get(1, qb=qb).DisplayName, "Ada")
        self.assertEqual(qb.get_report("ProfitAndLoss", {"date_macro": "This Month"})["Header"]["ReportName"],
                         "ProfitAndLoss")
        self.assertEqual(self.net.calls[1].params["date_macro"], "This Month")

    def test_local_server(self):
        self.net.add("http://127.0.0.1:8000/qbo/v3/company/{0}/query".format(REALM), response(body=CUSTOMERS))
        Customer.all(qb=self.qb(base_url="http://127.0.0.1:8000/"))
        self.assertEqual(len(self.net.calls), 1)

    def test_the_key_goes_only_to_the_configured_proxy(self):
        qb = self.qb()
        elsewhere = [
            "https://quickbooks.api.intuit.com/v3/company/{0}/query".format(REALM),
            "http://syncfreedom.com/qbo/v3/company/{0}/query".format(REALM),
            "https://syncfreedom.com.evil.example/qbo/v3/company/{0}/query".format(REALM),
            "https://syncfreedom.com/api/v1/qbo/companies/",
            "https://syncfreedom.com/qbo/v3x/company/{0}/query".format(REALM),
            # ../ that requests would resolve to /api/v1/qbo/companies/ after a naive prefix check
            "https://syncfreedom.com/qbo/v3/../../api/v1/qbo/companies/",
            "https://syncfreedom.com/qbo/v3/company/{0}/../../../../api/v1/qbo/companies/".format(REALM),
            # encoded dot segments, which requests decodes to a literal ../ and leaves for the server to resolve
            "https://syncfreedom.com/qbo/v3/company/{0}/%2e%2e/%2e%2e/%2E%2E/api/".format(REALM),
            "https://syncfreedom.com/qbo/v3/company/{0}/..%2f..%2f..%2fapi/".format(REALM),
            "https://syncfreedom.com/qbo/v3/company/{0}/%252e%252e/%252e%252e/api/".format(REALM),
            "https://syncfreedom.com/qbo/v3/company/{0}/.%2E/.%2e/api/".format(REALM),
            "https://syncfreedom.com/qbo/v3/company/{0}/./query".format(REALM),
            "https://syncfreedom.com/qbo/v3/company/{0}/..\\..\\api".format(REALM),
            "https://syncfreedom.com/qbo/v3/company/{0}/%5c..%5capi".format(REALM),
        ]
        for url in elsewhere:
            with self.subTest(url=url):
                with self.assertRaisesRegex(ValueError, "Refusing to send the SyncFreedom API key"):
                    qb.process_request("GET", url, headers={})
        self.assertEqual(self.net.calls, [])

    def test_url_is_sent_as_normalized(self):
        self.net.add(QUERY, response(body=CUSTOMERS))
        self.qb().process_request("POST", "https://SYNCFREEDOM.com/qbo/v3/company/{0}/query".format(REALM), headers={})
        self.assertEqual(self.net.calls[0].url, QUERY)

    def test_a_timeout_given_applies_to_connecting_and_reading(self):
        self.net.add(QUERY, response(body=CUSTOMERS))
        Customer.all(qb=self.qb(timeout=5))
        self.assertEqual(self.net.calls[0].timeout, 5)

    def test_redirects_are_never_followed(self):
        moved = response(301, text="Moved", headers={"Location": "https://www.syncfreedom.com/qbo/v3/company/1/query"})
        self.net.add(QUERY, moved)
        with self.assertRaisesRegex(SyncFreedomError, "redirected this request to https://www.syncfreedom.com"):
            Customer.all(qb=self.qb())
        self.assertEqual(len(self.net.calls), 1)
        self.assertFalse(self.net.calls[0].allow_redirects)

    def test_import_needs_neither_rauth_nor_future(self):
        import syncfreedom  # noqa: F401  (already imported; nothing in this suite imports rauth or future)

        self.assertFalse({"rauth", "future"} & set(sys.modules))

    def test_get_current_user_is_not_available(self):
        with self.assertRaisesRegex(NotImplementedError, "appcenter"):
            self.qb().get_current_user()
        self.assertEqual(self.net.calls, [])


class RealRequestPreparationTests(SyncFreedomTestCase):
    """Through requests' own Session.request, so netrc, session.auth, proxies and certificates apply as they would
    for real. Only the transport adapter is replaced."""

    def setUp(self):
        super().setUp()
        self.patch(mock.patch.object(requests.Session, "request", REAL_SESSION_REQUEST))
        self.sent = []

        def send(adapter, request, **kwargs):
            self.sent.append((request, kwargs))
            return response(body=CUSTOMERS if request.url.endswith("/query") else {"credit_balance_mills": 0,
                                                                                   "companies": []})

        self.patch(mock.patch.object(requests.adapters.HTTPAdapter, "send", send))
        netrc = self.write(self.home / "netrc", "machine syncfreedom.com login netrc-user password netrc-pass\n")
        os.environ["NETRC"] = str(netrc)

    def test_netrc_and_session_auth_do_not_replace_the_key(self):
        self.assertIsNotNone(requests.utils.get_netrc_auth(QUERY), "the netrc entry is in effect")
        qb = self.qb()
        Customer.all(qb=qb)
        qb.session.auth = ("session-user", "session-pass")
        Customer.all(qb=qb)
        SyncFreedomQBOConnections(api=qb.api)
        self.assertEqual([request.headers["Authorization"] for request, _ in self.sent], ["Bearer " + KEY] * 3)

    def test_session_proxies_and_certificates_still_apply(self):
        qb = self.qb()
        qb.session.verify = "C:/certs/company-ca.pem"
        qb.session.proxies = {"https": "http://proxy.example:8080"}
        Customer.all(qb=qb)
        request, settings = self.sent[0]
        self.assertEqual(request.headers["Authorization"], "Bearer " + KEY)
        self.assertEqual(settings["verify"], "C:/certs/company-ca.pem")
        self.assertEqual(settings["proxies"]["https"], "http://proxy.example:8080")

    def test_traversal_is_refused_before_preparation(self):
        with self.assertRaises(ValueError):
            self.qb().process_request("GET", "https://syncfreedom.com/qbo/v3/../../api/v1/qbo/companies/", headers={})
        self.assertEqual(self.sent, [])


class RefusalTests(SyncFreedomTestCase):
    def test_every_refusal_maps_to_its_exception(self):
        cases = [
            (400, "bad_request", BadRequestError),
            (401, "unauthorized", AuthenticationError),
            (402, "subscription_inactive", SubscriptionInactiveError),
            (402, "insufficient_credits", InsufficientCreditsError),
            (402, "budget_reached", BudgetReachedError),
            (403, "insufficient_scope", PermissionDeniedError),
            (403, "regulated_industry", RegulatedIndustryError),
            (404, "not_found", CompanyNotFoundError),
            (405, "method_not_allowed", BadRequestError),
            (409, "needs_reauth", NeedsReauthorizationError),
            (413, "too_large", RequestTooLargeError),
            (415, "unsupported_media_type", BadRequestError),
            (429, "rate_limited", RateLimitedError),
            (502, "intuit_unavailable", IntuitUnavailableError),
            (503, "intuit_unavailable", IntuitUnavailableError),
            (503, "busy", ServerBusyError),
            (504, "intuit_unavailable", IntuitUnavailableError),
        ]
        for status, code, exception in cases:
            with self.subTest(status=status, code=code):
                self.net.reset()
                self.net.add(CUSTOMER_URL, refusal(status, code, "Refused: " + code, retry_after=7))
                with self.assertRaises(exception) as caught:
                    self.qb().create_object("Customer", NEW_CUSTOMER)
                self.assertIs(type(caught.exception), exception, "402s and 403s are told apart by error code")
                self.assertEqual(caught.exception.error, code)
                self.assertEqual(caught.exception.status_code, status)
                self.assertEqual(caught.exception.detail, "Refused: " + code)
                self.assertEqual(caught.exception.retry_after, 7)
                self.assertEqual(len(self.net.calls), 1, "a write is never retried")

    def test_nginx_502_and_504_are_syncfreedom_refusals(self):
        # nginx's own pages when the proxy stops answering mid-call (502) or gives no answer within 180 s (504).
        for status in (502, 504):
            with self.subTest(status=status):
                self.net.reset()
                self.net.add(CUSTOMER_URL, refusal(status, "intuit_unavailable", NGINX_MESSAGE, retry_after=60))
                with self.assertRaises(IntuitUnavailableError) as caught:
                    self.qb().create_object("Customer", NEW_CUSTOMER)
                self.assertEqual((caught.exception.status_code, caught.exception.retry_after), (status, 60))
                self.assertEqual(caught.exception.detail, NGINX_MESSAGE)
                self.assertEqual((len(self.net.calls), self.net.sleeps), (1, []), "a write is never retried")

    def test_intuits_own_502_and_504_reach_python_quickbooks(self):
        for status in (502, 504):
            with self.subTest(status=status):
                self.net.reset()
                self.net.add(CUSTOMER_URL, response(status, text="<html>Gateway</html>"))
                with self.assertRaises(qb_exceptions.QuickbooksException) as caught:
                    self.qb().create_object("Customer", NEW_CUSTOMER)
                self.assertNotIsInstance(caught.exception, SyncFreedomError)
                self.assertEqual(len(self.net.calls), 1)

    def test_server_error_is_a_plain_syncfreedom_error_never_retried(self):
        message = "SyncFreedom hit an error. A write may have been saved: check before sending it again."
        for name, url, call in (("write", CUSTOMER_URL, lambda: self.qb().create_object("Customer", NEW_CUSTOMER)),
                                ("read", QUERY, lambda: Customer.all(qb=self.qb()))):
            with self.subTest(request=name):
                self.net.reset()
                self.net.add(url, refusal(500, "server_error", message), response(body=CUSTOMERS))
                with self.assertRaises(SyncFreedomError) as caught:
                    call()
                self.assertIs(type(caught.exception), SyncFreedomError)
                self.assertEqual((caught.exception.status_code, caught.exception.error), (500, "server_error"))
                self.assertEqual((caught.exception.detail, caught.exception.retry_after), (message, None))
                self.assertEqual((len(self.net.calls), self.net.sleeps), (1, []))

    def test_intuits_own_500_reaches_python_quickbooks(self):
        self.net.add(QUERY, response(500, text="Internal Server Error"), response(body=CUSTOMERS))
        with self.assertRaises(qb_exceptions.QuickbooksException) as caught:
            Customer.all(qb=self.qb())
        self.assertNotIsInstance(caught.exception, SyncFreedomError)
        self.assertEqual(len(self.net.calls), 1)

    def test_unknown_code_falls_back_to_the_status(self):
        self.net.add(QUERY, refusal(402, "some_future_reason", "Pay up."))
        with self.assertRaises(SubscriptionInactiveError):
            Customer.all(qb=self.qb())
        self.net.add(CUSTOMER_URL, refusal(418, "teapot"))
        with self.assertRaises(SyncFreedomError):
            self.qb().create_object("Customer", NEW_CUSTOMER)

    def test_missing_permissions_come_from_the_body_not_the_message(self):
        message = "This API key lacks the qbo:delete permission this request needs."
        cases = [
            (dict(missing_permissions=["qbo:create"]), ["qbo:create"]),
            (dict(missing_permissions=["qbo:create", "qbo:update"]), ["qbo:create", "qbo:update"]),
            ({}, []),  # the message names qbo:delete, but only the field counts
            (dict(missing_permissions="qbo:create"), []),
            (dict(missing_permissions=["qbo:create", 7, None]), ["qbo:create"]),
        ]
        for fields, expected in cases:
            with self.subTest(fields=fields):
                self.net.reset()
                self.net.add(CUSTOMER_URL, refusal(403, "insufficient_scope", message, **fields))
                with self.assertRaises(PermissionDeniedError) as caught:
                    self.qb().create_object("Customer", NEW_CUSTOMER)
                self.assertEqual(caught.exception.missing_permissions, expected)
                self.assertEqual(caught.exception.detail, message)

    def test_regulated_industry_is_not_a_permission_error(self):
        self.net.add(QUERY, refusal(403, "regulated_industry", "Not available for regulated industries."))
        with self.assertRaises(RegulatedIndustryError) as caught:
            Customer.all(qb=self.qb())
        self.assertNotIsInstance(caught.exception, PermissionDeniedError)
        self.assertEqual(len(self.net.calls), 1)

    def test_bad_requests_are_never_retried(self):
        for status, code in ((400, "bad_request"), (405, "method_not_allowed"), (415, "unsupported_media_type")):
            with self.subTest(code=code):
                self.net.reset()
                self.net.add(QUERY, refusal(status, code), response(body=CUSTOMERS))
                with self.assertRaises(BadRequestError):
                    Customer.all(qb=self.qb())
                self.assertEqual((len(self.net.calls), self.net.sleeps), (1, []))

    def test_a_response_without_the_header_is_never_a_refusal(self):
        # Intuit's own 403 and 402 look nothing like SyncFreedom's, but even one shaped like a refusal is Intuit's
        # without X-SyncFreedom-Error: 1.
        self.net.add(CUSTOMER_URL, response(403, {"error": "insufficient_scope", "message": "x"}))
        with self.assertRaises(qb_exceptions.QuickbooksException) as caught:
            self.qb().create_object("Customer", NEW_CUSTOMER)
        self.assertNotIsInstance(caught.exception, SyncFreedomError)

    def test_refusals_are_raised_before_python_quickbooks_parses_them(self):
        self.net.add(proxy("invoice/7/pdf"), refusal(402, "insufficient_credits", "No reads left."))
        with self.assertRaises(InsufficientCreditsError):
            self.qb().download_pdf("Invoice", 7)


class PassThroughTests(SyncFreedomTestCase):
    def test_intuit_fault_reaches_python_quickbooks_unchanged(self):
        self.net.add(CUSTOMER_URL, response(400, FAULT, headers={"intuit_tid": "abc"}))
        with self.assertRaises(qb_exceptions.QuickbooksException) as caught:
            self.qb().create_object("Customer", NEW_CUSTOMER)
        self.assertNotIsInstance(caught.exception, SyncFreedomError)
        self.assertEqual(caught.exception.error_code, 6240)
        self.assertEqual(caught.exception.message, "Duplicate Name Exists Error")

    def test_intuit_429_on_a_write_reaches_python_quickbooks_without_a_retry(self):
        self.net.add(CUSTOMER_URL, response(429, text="Too many requests", headers={"Retry-After": "5"}))
        with self.assertRaises(qb_exceptions.QuickbooksException) as caught:
            self.qb().create_object("Customer", NEW_CUSTOMER)
        self.assertNotIsInstance(caught.exception, SyncFreedomError)
        self.assertEqual(len(self.net.calls), 1)
        self.assertEqual(self.net.sleeps, [])

    def test_pdf_bytes(self):
        pdf = b"%PDF-1.4\n\x00\xff binary"
        self.net.add(proxy("invoice/7/pdf"), response(content=pdf, headers={"Content-Type": "application/pdf"}))
        invoice = Invoice()
        invoice.Id = 7
        self.assertEqual(invoice.download_pdf(qb=self.qb()), pdf)
        self.assertEqual(self.net.calls[0].headers["Accept"], "application/pdf, application/json")

    def test_multipart_upload(self):
        self.net.add(proxy("upload"), response(body={"AttachableResponse": [{"Attachable": {"Id": "9"}}]}))
        body = json.dumps({"FileName": "receipt.txt", "ContentType": "text/plain"})
        result = self.qb().create_object("Attachable", body, _file_bytes=b"hello")
        self.assertEqual(result["AttachableResponse"][0]["Attachable"]["Id"], "9")
        call = self.net.calls[0]
        self.assertEqual(call.method, "POST")
        self.assertTrue(call.headers["Content-Type"].startswith("multipart/form-data; boundary="))
        self.assertIn("aGVsbG8=", call.data)  # base64 of the file
        self.assertEqual(call.headers["Authorization"], "Bearer " + KEY)

    def test_send(self):
        self.net.add(proxy("invoice/7/send"), response(body={"Invoice": {"Id": "7", "EmailStatus": "EmailSent"}}))
        result = self.qb().misc_operation("invoice/7/send", "", "application/octet-stream")
        self.assertEqual(result["Invoice"]["EmailStatus"], "EmailSent")
        self.assertEqual(self.net.calls[0].headers["Content-Type"], "application/octet-stream")


class RetryTests(SyncFreedomTestCase):
    def test_reads_ride_out_brief_outages(self):
        self.net.add(QUERY,
                     requests.ConnectionError("reset"),
                     requests.Timeout("slow"),
                     response(502, text="Bad Gateway"),
                     response(body=CUSTOMERS))
        self.assertEqual(len(Customer.all(qb=self.qb())), 1)
        self.assertEqual(self.net.sleeps, [2, 4, 8])

    def test_get_retries_on_syncfreedom_503_and_intuit_429(self):
        self.net.add(proxy("customer/1"),
                     refusal(503, "intuit_unavailable", "Intuit is down", retry_after=30),
                     response(429, text="Too many requests", headers={"Retry-After": "5"}),
                     response(504, text="Gateway Timeout"),
                     response(body=CUSTOMER))
        self.assertEqual(Customer.get(1, qb=self.qb()).DisplayName, "Ada")
        self.assertEqual(self.net.sleeps, [30, 5, 8])

    def test_reads_retry_on_nginx_502_and_504(self):
        self.net.add(QUERY,
                     refusal(502, "intuit_unavailable", NGINX_MESSAGE, retry_after=60),
                     refusal(504, "intuit_unavailable", NGINX_MESSAGE, retry_after=60),
                     response(body=CUSTOMERS))
        self.assertEqual(len(Customer.all(qb=self.qb())), 1)
        self.assertEqual(self.net.sleeps, [60, 60])

        self.net.reset()
        self.net.add(QUERY, refusal(504, "intuit_unavailable", NGINX_MESSAGE, retry_after=60))
        with self.assertRaises(IntuitUnavailableError):
            Customer.all(qb=self.qb(retries=1))
        self.assertEqual(len(self.net.calls), 2)

    def test_reads_give_up_with_the_real_error(self):
        self.net.add(QUERY, refusal(503, "intuit_unavailable", "Intuit is down", retry_after=60))
        with self.assertRaises(IntuitUnavailableError):
            Customer.all(qb=self.qb(retries=2))
        self.assertEqual(self.net.sleeps, [60, 60])

        self.net.reset()
        self.net.add(QUERY, requests.ConnectionError("down"))
        with self.assertRaises(requests.ConnectionError):
            Customer.all(qb=self.qb(retries=0))

    def test_reads_retry_when_syncfreedom_is_busy(self):
        self.net.add(QUERY, refusal(503, "busy", "Too many large uploads.", retry_after=30), response(body=CUSTOMERS))
        self.assertEqual(len(Customer.all(qb=self.qb())), 1)
        self.assertEqual(self.net.sleeps, [30])

    def test_uploads_retry_only_when_syncfreedom_is_busy(self):
        upload = proxy("upload")
        body = json.dumps({"FileName": "receipt.txt", "ContentType": "text/plain"})
        done = response(body={"AttachableResponse": [{"Attachable": {"Id": "9"}}]})

        self.net.add(upload, refusal(503, "busy", retry_after=30), refusal(503, "busy", retry_after=30), done)
        result = self.qb().create_object("Attachable", body, _file_bytes=b"hello")
        self.assertEqual(result["AttachableResponse"][0]["Attachable"]["Id"], "9")
        self.assertEqual(self.net.sleeps, [30, 30])
        self.assertEqual(len({call.data for call in self.net.calls}), 1, "the same body is sent each time")

        self.net.reset()
        self.net.add(upload, refusal(503, "busy", retry_after=30))
        with self.assertRaises(ServerBusyError):
            self.qb(retries=1).create_object("Attachable", body, _file_bytes=b"hello")
        self.assertEqual(len(self.net.calls), 2)

        # Anything else may have reached QuickBooks, so an upload is not sent twice.
        for failure, expected in ((refusal(503, "intuit_unavailable", retry_after=1), IntuitUnavailableError),
                                  (response(502, text="Bad Gateway"), qb_exceptions.QuickbooksException),
                                  (requests.ConnectionError("reset"), requests.ConnectionError)):
            with self.subTest(failure=failure):
                self.net.reset()
                self.net.add(upload, failure, done)
                with self.assertRaises(expected):
                    self.qb().create_object("Attachable", body, _file_bytes=b"hello")
                self.assertEqual((len(self.net.calls), self.net.sleeps), (1, []))

    def test_syncfreedoms_own_429_is_not_retried(self):
        self.net.add(QUERY, refusal(429, "rate_limited", "Slow down.", retry_after=60))
        with self.assertRaises(RateLimitedError):
            Customer.all(qb=self.qb())
        self.assertEqual(len(self.net.calls), 1)

    def test_writes_and_batches_are_never_retried(self):
        qb = self.qb()
        writes = {
            "create": (CUSTOMER_URL, lambda: qb.create_object("Customer", NEW_CUSTOMER)),
            "update": (CUSTOMER_URL, lambda: qb.update_object("Customer", json.dumps({"Id": "1", "sparse": True}))),
            "delete": (CUSTOMER_URL, lambda: qb.delete_object("Customer", json.dumps({"Id": "1", "SyncToken": "0"}))),
            "batch": (proxy("batch"), lambda: qb.batch_operation(json.dumps({"BatchItemRequest": []}))),
            "send": (proxy("invoice/7/send"), lambda: qb.misc_operation("invoice/7/send", "")),
        }
        failures = [
            (response(503, text="Service Unavailable"), qb_exceptions.QuickbooksException),
            (refusal(503, "intuit_unavailable", retry_after=1), IntuitUnavailableError),
            (refusal(502, "intuit_unavailable"), IntuitUnavailableError),
            (refusal(502, "intuit_unavailable", NGINX_MESSAGE, retry_after=60), IntuitUnavailableError),
            (refusal(504, "intuit_unavailable", NGINX_MESSAGE, retry_after=60), IntuitUnavailableError),
            (refusal(503, "busy", retry_after=1), ServerBusyError),
            (response(504, text="Gateway Timeout"), qb_exceptions.QuickbooksException),
            (requests.ConnectionError("reset"), requests.ConnectionError),
            (requests.Timeout("slow"), requests.Timeout),
        ]
        for name, (url, write) in writes.items():
            for failure, expected in failures:
                with self.subTest(write=name, failure=type(failure).__name__):
                    self.net.reset()
                    self.net.add(url, failure, response(body=CUSTOMER))
                    with self.assertRaises(expected):
                        write()
                    self.assertEqual(len(self.net.calls), 1)
                    self.assertEqual(self.net.sleeps, [])

    def test_certificate_and_proxy_errors_are_not_retried(self):
        for error in (requests.exceptions.SSLError("bad certificate"), requests.exceptions.ProxyError("refused")):
            with self.subTest(error=type(error).__name__):
                self.net.reset()
                self.net.add(QUERY, error)
                with self.assertRaises(type(error)):
                    Customer.all(qb=self.qb())
                self.assertEqual((self.net.sleeps, len(self.net.calls)), ([], 1))

    def test_long_retry_after_is_capped(self):
        self.net.add(QUERY, response(503, text="x", headers={"Retry-After": "3600"}), response(body=CUSTOMERS))
        Customer.all(qb=self.qb())
        self.assertEqual(self.net.sleeps, [120])

    def test_retry_after_as_an_http_date(self):
        fixed_now = dt.datetime(2026, 11, 28, 12, 0, 0, tzinfo=dt.timezone.utc)
        later = format_datetime(fixed_now + dt.timedelta(seconds=60), usegmt=True)
        self.net.add(QUERY, response(503, text="x", headers={"Retry-After": later}), response(body=CUSTOMERS))
        with mock.patch.object(client_module, "_now", lambda: fixed_now):
            Customer.all(qb=self.qb())
        self.assertEqual(self.net.sleeps, [60])

    def test_retry_after_values(self):
        cases = [("120", 120), (" 7 ", 7), ("-5", 0), ("Thu, 01 Jan 1970 00:00:00 GMT", 0), ("soon", None),
                 ("", None), (None, None)]
        for header, expected in cases:
            with self.subTest(header=header):
                self.assertEqual(_retry_after(header), expected)
