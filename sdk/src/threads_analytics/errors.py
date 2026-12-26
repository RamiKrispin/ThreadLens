"""Errors raised by the SDK. None of them contain the access token or a request URL."""

from __future__ import annotations


class ThreadsError(Exception):
    """Base class for every error the SDK raises."""


class InvalidInputError(ThreadsError, ValueError):
    """An argument is wrong. No request was sent."""


class TokenError(ThreadsError):
    """The access token is missing or malformed. No request was sent."""


class RequestBudgetError(ThreadsError):
    """The client reached its own `max_requests` limit."""


class NetworkError(ThreadsError):
    """Threads could not be reached, also after retrying."""


class ResponseFormatError(ThreadsError):
    """Threads answered in a form the SDK does not recognize."""


class PaginationError(ResponseFormatError):
    """The list of posts could not be followed to its end, so it is incomplete."""


class ThreadsApiError(ThreadsError):
    """Threads refused a request."""

    def __init__(
        self,
        message: str,
        *,
        http_status: int,
        code: int | None = None,
        subcode: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.code = code
        self.subcode = subcode
        self.retry_after = retry_after
        """Seconds Threads asked to wait, if it said so."""


class AuthenticationError(ThreadsApiError):
    """The access token is expired, revoked or not valid."""


class PermissionDeniedError(ThreadsApiError):
    """The token works but lacks the permission this request needs."""


class InvalidRequestError(ThreadsApiError):
    """Threads did not accept a parameter or field."""


class NotFoundError(InvalidRequestError):
    """The post does not exist, or this account can't read it."""


class RateLimitError(ThreadsApiError):
    """Too many requests. `retry_after` holds the wait in seconds when Threads gives one."""


class ServerError(ThreadsApiError):
    """A temporary problem at Threads that remained after retrying."""


class InvalidRecordWarning(UserWarning):
    """Threads returned a post that could not be read, so it was skipped."""


class UnreliableMetricWarning(UserWarning):
    """Threads returned a number that is known to be wrong. Shown once per client."""
