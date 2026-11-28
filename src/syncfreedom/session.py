from requests_oauthlib import OAuth2Session


class SyncFreedomOAuth2Session(OAuth2Session):
    """The requests session python-quickbooks sends QuickBooks API calls through.

    It holds only the access token. SyncFreedom keeps the refresh token, and SyncFreedomQuickBooks swaps in a new
    session when it gets a new access token.
    """

    def __init__(self, access_token, service=None, *args, **kwargs):
        # `service` and the extra arguments are accepted for compatibility with 1.0, which built a rauth session.
        super().__init__(token={"access_token": access_token, "token_type": "Bearer"})
