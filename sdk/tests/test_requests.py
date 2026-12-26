"""Timeouts, retries, limits and errors."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fake_api import FakeThreads, error

from threads_analytics import (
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


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (error(400, 190, error_subcode=463), AuthenticationError),
        (error(500, 190), AuthenticationError),
        (error(200, 190), AuthenticationError),
        (error(401), AuthenticationError),
        (error(400, 10), PermissionDeniedError),
        (error(403, 200), PermissionDeniedError),
        (error(403), PermissionDeniedError),
        (error(400, 100), InvalidRequestError),
        (error(400), InvalidRequestError),
        (error(400, 100, error_subcode=33), NotFoundError),
        (httpx.Response(404, text="nothing"), NotFoundError),
        (error(400, 368), ThreadsApiError),
        (httpx.Response(302), ThreadsApiError),
        (httpx.Response(200, json={"error": "text"}), ThreadsApiError),
    ],
)
def test_lasting_errors_are_not_retried(
    api: FakeThreads, reply: httpx.Response, expected: type[ThreadsApiError]
) -> None:
    api.queue = [reply]
    with api.client() as client, pytest.raises(ThreadsApiError) as caught:
        client.me()
    assert type(caught.value) is expected
    assert caught.value.http_status == reply.status_code
    assert len(api.requests) == 1


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (error(429), RateLimitError),
        (error(400, 4), RateLimitError),
        (error(400, 17), RateLimitError),
        (error(400, 613), RateLimitError),
        (error(400, 80002), RateLimitError),
        (error(400, 2), ServerError),
        (error(400, 999, is_transient=True), ServerError),
        (httpx.Response(503, text="down"), ServerError),
        (httpx.ConnectError("x"), NetworkError),
        (httpx.ReadTimeout("x"), NetworkError),
        (httpx.RemoteProtocolError("x"), NetworkError),
    ],
)
def test_temporary_errors_are_retried(
    api: FakeThreads, reply: httpx.Response | Exception, expected: type[Exception]
) -> None:
    api.queue = [reply]
    with api.client() as client:
        assert client.me().id == "100"  # the second attempt works
        assert client.requests_sent == 2
        assert api.waits == [1.0]

        api.queue, api.waits[:] = [reply] * 4, []
        with pytest.raises(expected):
            client.me()
        assert client.requests_sent == 6
        assert api.waits == [1.0, 2.0, 4.0]


def test_error_details(api: FakeThreads) -> None:
    api.queue = [error(400, 190, "Session has expired", error_subcode=463)]
    with api.client() as client, pytest.raises(AuthenticationError) as caught:
        client.me()
    assert str(caught.value) == "Session has expired (HTTP 400, code 190, subcode 463)"
    assert (caught.value.code, caught.value.subcode) == (190, 463)


@pytest.mark.parametrize("header", ["30", "Fri, 25 Dec 2026 18:00:30 GMT"])
def test_waits_as_long_as_threads_asks(api: FakeThreads, header: str) -> None:
    api.queue = [error(429, headers={"Retry-After": header})]
    with api.client() as client:
        client.me()
    assert api.waits == [30.0]


def test_long_wait_is_left_to_the_caller(api: FakeThreads) -> None:
    api.queue = [error(429, headers={"Retry-After": "3600"})]
    with api.client() as client, pytest.raises(RateLimitError) as caught:
        client.me()
    assert caught.value.retry_after == 3600
    assert api.waits == []
    assert len(api.requests) == 1


def test_unreadable_retry_after_is_ignored(api: FakeThreads) -> None:
    api.queue = [error(429, headers={"Retry-After": "soon"})]
    with api.client() as client:
        client.me()
    assert api.waits == [1.0]


def test_jitter_spreads_the_waits(api: FakeThreads) -> None:
    api.queue = [error(429), error(429)]
    with api.client(jitter=lambda: 0.5) as client:
        client.me()
    assert api.waits == [1.5, 3.0]


def test_retries_count_toward_the_budget(api: FakeThreads) -> None:
    api.queue = [error(503)] * 4
    with api.client(max_requests=2) as client:
        with pytest.raises(RequestBudgetError):
            client.me()
        assert client.requests_sent == len(api.requests) == 2


@pytest.mark.parametrize("text", ["<html>", "[]", "null", "\ufeff{}"])
def test_strange_success_is_reported(api: FakeThreads, text: str) -> None:
    api.queue = [httpx.Response(200, text=text)]
    with api.client() as client, pytest.raises(ResponseFormatError):
        client.me()


def test_timeouts_are_set(api: FakeThreads) -> None:
    with api.client() as client:
        client.me()
    timeout = api.requests[0].extensions["timeout"]
    assert (timeout["connect"], timeout["read"]) == (5.0, 20.0)


@pytest.mark.parametrize(
    "options",
    [
        {"api_version": "../v1"},
        {"read_timeout": 0},
        {"max_retries": -1},
        {"max_requests": 0},
    ],
)
def test_bad_settings(api: FakeThreads, options: dict[str, Any]) -> None:
    with pytest.raises(InvalidInputError):
        api.client(**options)
