"""Public errors contain no upstream bodies, credentials, or request values."""


class Trading212Error(Exception):
    """An expected, safe-to-display API failure."""


class AuthenticationError(Trading212Error):
    pass


class RateLimitError(Trading212Error):
    pass


class UpstreamError(Trading212Error):
    pass


class MutationOutcomeUnknownError(UpstreamError):
    def __init__(self) -> None:
        super().__init__(
            "The mutation's outcome may be unknown. Trading 212 may have processed "
            "the request. Check your account (including current orders and order "
            "history for trades) before trying again. Do not retry automatically."
        )


class InvalidResponseError(Trading212Error):
    pass


class RequestError(Trading212Error):
    pass
