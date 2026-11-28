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
    """Base class for every error this package raises."""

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

    `missing_permission` is "read", "create", "update" or "delete" when SyncFreedom said which.
    """

    def __init__(self, detail="", status_code=None, retry_after=None, error=None, missing_permission=None):
        super().__init__(detail, status_code, retry_after, error)
        self.missing_permission = missing_permission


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
    """413 `too_large`: the request body is over SyncFreedom's limit (100 MB)."""


class RateLimitedError(SyncFreedomError):
    """429 from SyncFreedom itself. Wait `retry_after` seconds. (A 429 from Intuit reaches python-quickbooks.)"""


class IntuitUnavailableError(SyncFreedomError):
    """503 `intuit_unavailable`: Intuit did not answer, even after retries. Try again after `retry_after` seconds."""
