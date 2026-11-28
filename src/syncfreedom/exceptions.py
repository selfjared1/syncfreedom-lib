"""Errors raised when SyncFreedom.com refuses or cannot answer a request.

Every error is a SyncFreedomError. `detail` holds SyncFreedom's own message and `status_code` the HTTP status.
"""


class SyncFreedomError(Exception):
    """Base class for every error this package raises."""

    def __init__(self, detail="", status_code=None, retry_after=None):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code
        self.retry_after = retry_after

    def __str__(self):
        if self.status_code is None:
            return self.detail
        return "{0} (HTTP {1})".format(self.detail, self.status_code)


class AuthenticationError(SyncFreedomError):
    """401: wrong email or password, or a missing or revoked API key."""


class SubscriptionInactiveError(SyncFreedomError):
    """402: the SyncFreedom QuickBooks Online plan is not active."""


class PermissionDeniedError(SyncFreedomError):
    """403: the API key is read-only. Getting a token needs a key created with "Allow writes" checked."""


class CompanyNotFoundError(SyncFreedomError, ValueError):
    """The company is not connected under this SyncFreedom account.

    Also a ValueError, which is what 1.0 raised when a company name or realm id was not in the list.
    """


class AmbiguousCompanyError(SyncFreedomError, ValueError):
    """More than one connected company has the name asked for. Pass company_id instead."""


class NeedsReauthorizationError(SyncFreedomError):
    """409: Intuit refused the connection. Reconnect the company in the SyncFreedom dashboard."""


class RateLimitedError(SyncFreedomError):
    """429: too many wrong passwords from this network. Wait `retry_after` seconds."""


class IntuitUnavailableError(SyncFreedomError):
    """503: Intuit could not refresh the token just now. Retry after `retry_after` seconds."""
