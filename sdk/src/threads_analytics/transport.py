"""Sends requests to Threads: timeouts, retries, limits and clear errors.

The token is added in `_TokenTransport`, below httpx's own logging and error handling. The
requests that httpx logs or attaches to its errors therefore never contain it.
"""

from __future__ import annotations

import json
import random
import re
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from .auth import TokenProvider, redact
from .errors import (
    AuthenticationError,
    InvalidInputError,
    InvalidRequestError,
    NetworkError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    RequestBudgetError,
    ResponseFormatError,
    ServerError,
    ThreadsApiError,
)

API_HOST = "graph.threads.com"
API_VERSION = "v1.0"
REFRESH_URL = f"https://{API_HOST}/refresh_access_token"
"""The only address without a version."""

# https://developers.facebook.com/docs/graph-api/guides/error-handling
_TOKEN_CODES = {102, 190}
_PERMISSION_CODES = {3, 10, *range(200, 300)}
_RATE_CODES = {4, 17, 32, 341, 613, *range(80000, 80015)}
_TEMPORARY_CODES = {1, 2}
_NOT_FOUND_SUBCODE = 33

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


class _TokenTransport(httpx.BaseTransport):
    """Adds the token to a private copy of each request, and only for the Threads host."""

    def __init__(self, tokens: TokenProvider, inner: httpx.BaseTransport | None) -> None:
        self._tokens = tokens
        self._owned = inner is None
        self._inner = inner if inner is not None else httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.scheme != "https" or request.url.host != API_HOST:
            raise httpx.UnsupportedProtocol("The token is only sent to Threads over https.")
        token = {"access_token": self._tokens.get_token().get_secret_value()}
        if request.url.path.endswith("/debug_token"):
            token["input_token"] = token["access_token"]  # the token asks about itself
        return self._inner.handle_request(
            httpx.Request(
                request.method,
                request.url.copy_merge_params(token),
                headers=request.headers,
                extensions=request.extensions,
            )
        )

    def close(self) -> None:
        if self._owned:
            self._inner.close()


class Transport:
    """Read-only access to the Threads API."""

    def __init__(
        self,
        tokens: TokenProvider,
        *,
        api_version: str = API_VERSION,
        connect_timeout: float = 5.0,
        read_timeout: float = 20.0,
        max_retries: int = 3,
        max_wait: float = 60.0,
        max_requests: int | None = None,
        http_transport: httpx.BaseTransport | None = None,
        clock: Clock = utc_now,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        if not re.fullmatch(r"v[0-9]+\.[0-9]+", api_version):
            raise InvalidInputError("api_version must look like v1.0.")
        if connect_timeout <= 0 or read_timeout <= 0:
            raise InvalidInputError("Timeouts must be above 0 seconds.")
        if max_retries < 0 or max_wait < 0:
            raise InvalidInputError("max_retries and max_wait can't be negative.")
        if max_requests is not None and max_requests < 1:
            raise InvalidInputError("max_requests must be at least 1.")
        self._tokens = tokens
        self._max_retries = max_retries
        self._max_wait = max_wait
        self._max_requests = max_requests
        self._clock = clock
        self._sleep = sleep
        self._jitter = jitter
        self.requests_sent = 0
        self._http = httpx.Client(
            base_url=f"https://{API_HOST}/{api_version}/",
            timeout=httpx.Timeout(read_timeout, connect=connect_timeout),
            transport=_TokenTransport(tokens, http_transport),
            follow_redirects=False,
            headers={"Accept": "application/json", "User-Agent": "threads-analytics"},
        )

    def close(self) -> None:
        self._http.close()

    def get(self, path: str, params: Mapping[str, str | int]) -> dict[str, Any]:
        """One read, repeated after a temporary failure."""
        attempt = 0
        while True:
            result = self._try_once(path, params)
            if isinstance(result, dict):
                return result
            wait = self._wait_before_retry(result, attempt)
            if wait is None:
                raise result
            self._sleep(wait)
            attempt += 1

    def _try_once(
        self, path: str, params: Mapping[str, str | int]
    ) -> dict[str, Any] | NetworkError | ThreadsApiError:
        self._tokens.get_token()  # a missing token is reported before anything is counted
        if self._max_requests is not None and self.requests_sent >= self._max_requests:
            raise RequestBudgetError(
                f"The limit of {self._max_requests} requests was reached, counting retries."
            )
        self.requests_sent += 1
        failure = ""
        try:
            response = self._http.get(path, params=dict(params))
        except httpx.TimeoutException:
            failure = "Threads did not answer in time."
        except httpx.RequestError as err:
            failure = f"Threads could not be reached ({type(err).__name__})."
        if failure:
            # Built outside the except block, so httpx's error is not attached to this one.
            return NetworkError(failure)
        return self._read(response)

    def _read(self, response: httpx.Response) -> dict[str, Any] | ThreadsApiError:
        body: Any = None
        try:
            body = json.loads(response.content)
        except ValueError:  # includes text that is not valid UTF-8
            body = None
        if isinstance(body, dict) and "error" in body:
            error = body["error"]
            return self._api_error(response, error if isinstance(error, dict) else {})
        if not response.is_success:
            return self._api_error(response, {})
        if not isinstance(body, dict):
            raise ResponseFormatError("Threads sent a response that is not a JSON object.")
        return body

    def _api_error(self, response: httpx.Response, error: Mapping[str, Any]) -> ThreadsApiError:
        status = response.status_code
        code, subcode = _integer(error.get("code")), _integer(error.get("error_subcode"))
        kind: type[ThreadsApiError]
        # Meta's code says more than the HTTP status, so it decides first.
        if code in _TOKEN_CODES:
            kind = AuthenticationError
        elif code in _RATE_CODES:
            kind = RateLimitError
        elif code in _PERMISSION_CODES:
            kind = PermissionDeniedError
        elif code in _TEMPORARY_CODES or error.get("is_transient") is True:
            kind = ServerError
        elif subcode == _NOT_FOUND_SUBCODE or (code is None and status == 404):
            kind = NotFoundError
        elif code == 100:
            kind = InvalidRequestError
        elif status == 401:
            kind = AuthenticationError
        elif status == 403:
            kind = PermissionDeniedError
        elif status == 429:
            kind = RateLimitError
        elif status >= 500:
            kind = ServerError
        elif status == 400 and code is None:
            kind = InvalidRequestError
        else:
            kind = ThreadsApiError

        message = error.get("message")
        text = message if isinstance(message, str) and message else "Threads gave no reason."
        details = f"HTTP {status}" + (f", code {code}" if code is not None else "")
        if subcode is not None:
            details += f", subcode {subcode}"
        return kind(
            f"{redact(text, self._tokens.get_token())} ({details})",
            http_status=status,
            code=code,
            subcode=subcode,
            retry_after=self._retry_after(response.headers.get("Retry-After")),
        )

    def _retry_after(self, header: str | None) -> float | None:
        if header is None:
            return None
        if re.fullmatch(r"\s*[0-9]{1,9}\s*", header):
            return float(header)
        try:
            when = parsedate_to_datetime(header)
        except ValueError:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        return max(0.0, (when - self._clock()).total_seconds())

    def _wait_before_retry(
        self, error: NetworkError | ThreadsApiError, attempt: int
    ) -> float | None:
        """Seconds to wait, or None when trying again would not help."""
        if attempt >= self._max_retries:
            return None
        if not isinstance(error, NetworkError | RateLimitError | ServerError):
            return None
        backoff = min(float(2**attempt) * (1 + self._jitter()), self._max_wait)
        asked = error.retry_after if isinstance(error, ThreadsApiError) else None
        if asked is None:
            return backoff
        # Never retry sooner than Threads asked. A long wait is left to the caller.
        return max(asked, backoff) if asked <= self._max_wait else None


def _integer(value: object) -> int | None:
    return value if type(value) is int else None
