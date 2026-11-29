"""Errors raised when SyncFreedom.com refuses or cannot answer a request.

Every error is a SyncFreedomError:
- `detail`: SyncFreedom's own message
- `status_code`: the HTTP status
- `error`: SyncFreedom's error code, such as "insufficient_credits"
- `retry_after`: seconds to wait, when the server said

Errors from QuickBooks itself (a `Fault`, or Intuit's own 429) are not SyncFreedomErrors. They reach python-quickbooks
unchanged and raise its exceptions, as they always have.
"""


class SyncFreedomError(Exception):
    """Base class for every error this package raises.

    Raised as itself for 500 `server_error`, an error of SyncFreedom's own. It is never retried: a write may have been
    saved, so check before sending it again, or resend it with the same python-quickbooks `request_id`.
    """

    def __init__(self, detail="", status_code=None, retry_after=None, error=None):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code
        self.retry_after = retry_after
        self.error = error

    def __str__(self):
        if self.status_code is None:
            return self.detail
        return "{0} (HTTP {1})".format(self.detail, self.status_code)


class BadRequestError(SyncFreedomError):
    """400 `bad_request`, 405 `method_not_allowed` or 415 `unsupported_media_type`: SyncFreedom could not accept the
    request as sent (a body it can't read safely, a method other than GET and POST, or an unsupported content type).
    It is a bug in the request, so it is never retried."""


class AuthenticationError(SyncFreedomError):
    """401 `unauthorized`: the API key is missing, wrong or revoked."""


class SubscriptionInactiveError(SyncFreedomError):
    """402 `subscription_inactive`: the SyncFreedom QuickBooks Online plan is not active."""


class InsufficientCreditsError(SyncFreedomError):
    """402 `insufficient_credits`: this month's included reads for the company are used up and there are no credits
    left. Writes still go through. Add credits in the SyncFreedom dashboard."""


class BudgetReachedError(SyncFreedomError):
    """402 `budget_reached`: a read would go over a monthly budget. The message names the budget (account, company or
    API key)."""


class PermissionDeniedError(SyncFreedomError):
    """403 `insufficient_scope`: the API key lacks the permission this request needs.

    `missing_permissions` lists what is missing, as SyncFreedom names it, e.g. ["qbo:create"]. Create a key with those
    permissions under API keys in the SyncFreedom dashboard.
    """

    def __init__(self, detail="", status_code=None, retry_after=None, error=None, missing_permissions=None):
        super().__init__(detail, status_code, retry_after, error)
        self.missing_permissions = list(missing_permissions or [])


class RegulatedIndustryError(SyncFreedomError):
    """403 `regulated_industry`: the account declared a regulated industry, so QuickBooks Online can't be used
    through SyncFreedom."""


class CompanyNotFoundError(SyncFreedomError, ValueError):
    """404 `not_found`, or no listed company matches: the company is not connected under this SyncFreedom account.

    Also a ValueError, which is what 1.0 raised when a company name or realm id was not in the list.
    """


class AmbiguousCompanyError(SyncFreedomError, ValueError):
    """More than one connected company has the name asked for. Pass company_id instead."""


class NeedsReauthorizationError(SyncFreedomError):
    """409 `needs_reauth`: Intuit refused the connection. Reconnect the company in the SyncFreedom dashboard."""


class RequestTooLargeError(SyncFreedomError):
    """413 `too_large`: the request body is over SyncFreedom's limit: 10 MB, or 100 MB for an attachment upload."""


class RateLimitedError(SyncFreedomError):
    """Kept so 1.x code that catches it still imports. SyncFreedom never answers 429 itself, so nothing in 2.0 raises it:
    every 429 is Intuit's and reaches python-quickbooks."""


class IntuitUnavailableError(SyncFreedomError):
    """502, 503 or 504 `intuit_unavailable`: Intuit did not answer in time, answered with a redirect, or SyncFreedom's
    proxy stopped answering mid-call. Reads are retried first; writes never are. A write may have been saved, so retry it
    with the same python-quickbooks `request_id`. Try again after `retry_after` seconds."""


class ServerBusyError(SyncFreedomError):
    """503 `busy`: SyncFreedom is already handling as many large uploads (over 10 MB) as it allows. Nothing reached
    QuickBooks. Reads and uploads are retried; this is raised when the retries run out. Try again after `retry_after`
    seconds."""
