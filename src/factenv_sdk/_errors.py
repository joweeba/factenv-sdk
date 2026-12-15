from __future__ import annotations

from typing import Any, Optional


class FactEnvError(Exception):
    """Base class for every error the SDK raises."""


class TransportError(FactEnvError):
    """The service could not be reached (DNS, connection, TLS or timeout) after the configured retries."""


class APIError(FactEnvError):
    """The service answered with an HTTP error status."""

    def __init__(self, status: int, detail: Any, method: str = "", path: str = ""):
        self.status, self.detail, self.method, self.path = status, detail, method, path
        super().__init__(f"{method} {path} -> HTTP {status}: {detail}")


class AuthenticationError(APIError):
    """401: no token, or the token is wrong or revoked."""


class PermissionDeniedError(APIError):
    """403: the token is valid but may not use this route (admin-only routes)."""


class NotFoundError(APIError):
    """404: unknown task, result, batch or artifact."""


class BadRequestError(APIError):
    """400/422: the request was rejected (bad archive, unknown task_id, invalid options)."""


class PayloadTooLargeError(APIError):
    """413: the archive exceeds the server's upload limit."""


class RateLimitError(APIError):
    """429: too many of your requests are in flight at once (the server allows 10 per token), and no slot freed up
    within the call's timeout. Nothing was done, so the call is safe to repeat. The client already retried it after
    each Retry-After until the timeout ran out (or did not retry, with max_retries=0)."""


class ServerError(APIError):
    """5xx: the service (or its reverse proxy) failed. 503 on generation routes means generation is disabled."""


class GradingTimeout(FactEnvError):
    """A wait_* helper gave up before the work finished. The work continues on the server."""

    def __init__(self, msg: str, last: Optional[dict] = None):
        super().__init__(msg)
        self.last = last


def from_status(status: int, detail: Any, method: str, path: str) -> APIError:
    cls = {400: BadRequestError, 401: AuthenticationError, 403: PermissionDeniedError, 404: NotFoundError,
           413: PayloadTooLargeError, 422: BadRequestError,
           429: RateLimitError}.get(status)
    if cls is None:
        cls = ServerError if status >= 500 else APIError
    return cls(status, detail, method, path)
