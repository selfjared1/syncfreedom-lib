"""Use python-quickbooks with QuickBooks Online companies connected on SyncFreedom.com."""

__version__ = "2.0.0"

from .client import (  # noqa: E402  (client reads __version__ above)
    SyncFreedomAPI,
    SyncFreedomQBOConnection,
    SyncFreedomQBOConnections,
    SyncFreedomQuickBooks,
    _REMOVED_NAMES,
)
from .exceptions import (  # noqa: E402
    AmbiguousCompanyError,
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
)


def __getattr__(name):
    """`from syncfreedom import SyncFreedomAuthClient` and the like say what replaced them in 2.0."""
    if name in _REMOVED_NAMES:
        raise ImportError(_REMOVED_NAMES[name])
    raise AttributeError("module {0!r} has no attribute {1!r}".format(__name__, name))


__all__ = [
    "__version__",
    "SyncFreedomAPI",
    "SyncFreedomQBOConnection",
    "SyncFreedomQBOConnections",
    "SyncFreedomQuickBooks",
    "AmbiguousCompanyError",
    "AuthenticationError",
    "BadRequestError",
    "BudgetReachedError",
    "CompanyNotFoundError",
    "InsufficientCreditsError",
    "IntuitUnavailableError",
    "NeedsReauthorizationError",
    "PermissionDeniedError",
    "RateLimitedError",
    "RegulatedIndustryError",
    "RequestTooLargeError",
    "ServerBusyError",
    "SubscriptionInactiveError",
    "SyncFreedomError",
]
