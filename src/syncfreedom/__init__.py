"""Use python-quickbooks with QuickBooks Online companies connected on SyncFreedom.com."""

__version__ = "1.1.0"

from .client import (  # noqa: E402  (client reads __version__ above)
    Environments,
    SyncFreedomAPI,
    SyncFreedomAuthClient,
    SyncFreedomQBOConnection,
    SyncFreedomQBOConnections,
    SyncFreedomQuickBooks,
)
from .exceptions import (  # noqa: E402
    AmbiguousCompanyError,
    AuthenticationError,
    CompanyNotFoundError,
    IntuitUnavailableError,
    NeedsReauthorizationError,
    PermissionDeniedError,
    RateLimitedError,
    SubscriptionInactiveError,
    SyncFreedomError,
)

__all__ = [
    "__version__",
    "Environments",
    "SyncFreedomAPI",
    "SyncFreedomAuthClient",
    "SyncFreedomQBOConnection",
    "SyncFreedomQBOConnections",
    "SyncFreedomQuickBooks",
    "AmbiguousCompanyError",
    "AuthenticationError",
    "CompanyNotFoundError",
    "IntuitUnavailableError",
    "NeedsReauthorizationError",
    "PermissionDeniedError",
    "RateLimitedError",
    "SubscriptionInactiveError",
    "SyncFreedomError",
]
