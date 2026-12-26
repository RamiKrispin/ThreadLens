"""Shows what step 1 can do, against the simulated API. Each line is checked, not only printed."""

from __future__ import annotations

import contextlib
import io
import logging
import sys
import warnings
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "tests"))

import httpx
from fake_api import NOW, TOKEN, FakeThreads, error, make_post

from threads_analytics import (
    AuthenticationError,
    MetricValue,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    ThreadsApiError,
    TokenError,
)
from threads_analytics.auth import EnvToken

results: list[bool] = []


def check(name: str, passed: bool, shown: object) -> None:
    results.append(passed)
    print(f"  {'PASS' if passed else 'FAIL'}  {name}: {shown}")


def failure(api: FakeThreads, reply: httpx.Response) -> ThreadsApiError | None:
    api.queue = [reply]
    try:
        with api.client(max_retries=0) as client:
            client.me()
    except ThreadsApiError as err:
        return err
    return None


def main() -> None:
    print("Reading the account and posts")
    api = FakeThreads()
    with api.client() as client:
        account = client.me()
        check("account", account.username == "example_author", account.username)
        api.requests.clear()
        ids = [post.id for post in client.iter_posts(page_size=3)]
        shown = f"{len(ids)} posts from {len(api.requests)} pages"
        check("all pages", len(ids) == 7 and len(api.requests) == 3, shown)
        check("no duplicates", len(set(ids)) == len(ids), f"{len(set(ids))} different IDs")
        recent = list(client.iter_posts(since=NOW - timedelta(hours=3), until=NOW))
        check("date range", len(recent) == 3, f"{len(recent)} posts in the last 3 hours")
        post = client.get_post(ids[2])
        check("one post", post.text == "Example post 3", f"{post.published_at} | {post.text}")

    repeated = make_post(2)
    api = FakeThreads()
    api.pages = {
        None: {"data": [make_post(1), repeated], "paging": {"cursors": {"after": "a"}}},
        "a": {"data": [repeated, make_post(3)]},
    }
    with api.client() as client:
        count = len(list(client.iter_posts()))
    check("post repeated on two pages", count == 3, f"4 received, {count} returned")

    print("\nMissing values and bad records")
    zero, missing = MetricValue.from_raw(0), MetricValue.from_raw(None)
    check("real zero", zero.value == 0, f"value={zero.value} status={zero.status}")
    shown = f"value={missing.value} status={missing.status}"
    check("missing stat", missing.value is None, shown)
    api = FakeThreads([make_post(1), make_post(2, timestamp=None)])
    with warnings.catch_warnings(record=True) as caught, api.client() as client:
        warnings.simplefilter("always")
        count = len(list(client.iter_posts()))
    check("bad record", count == 1 and len(caught) == 1, caught[0].message if caught else "none")

    print("\nFailures")
    api = FakeThreads()
    api.queue = [error(503), httpx.ReadTimeout("x")]
    with api.client() as client:
        client.me()
        sent = client.requests_sent
    check("two failures, then success", sent == 3, f"{sent} requests, waited {api.waits} seconds")
    cases = [
        ("expired token", AuthenticationError, error(400, 190, "Session has expired")),
        ("missing permission", PermissionDeniedError, error(400, 10, "Permission needed")),
        ("too many requests", RateLimitError, error(400, 4, "Application request limit")),
        ("unknown post", NotFoundError, error(400, 100, "Does not exist", error_subcode=33)),
    ]
    for name, kind, reply in cases:
        err = failure(FakeThreads(), reply)
        check(name, type(err) is kind, f"{type(err).__name__}: {err}")
    message = ""
    try:
        EnvToken("THREADS_VARIABLE_THAT_IS_NOT_SET").get_token()
    except TokenError as err_token:
        message = str(err_token)
    check("token not set", "is not set" in message, message)

    print("\nToken safety")
    log = io.StringIO()
    handler = logging.StreamHandler(log)
    logging.getLogger().addHandler(handler)
    logging.getLogger().setLevel(logging.DEBUG)
    api = FakeThreads()
    with api.client() as client:
        text = "".join(repr(page) for page in client.iter_post_pages(page_size=2)) + repr(client)
    text += str(failure(api, error(400, 190, f"Bad token {TOKEN}"))) + log.getvalue()
    lines = len(log.getvalue().splitlines())
    logging.getLogger().removeHandler(handler)
    received = api.sent("access_token").count(TOKEN)
    check("token reaches the API", received == len(api.requests), f"{received} requests")
    check(
        "token stays hidden", TOKEN not in text, f"searched results, errors and {lines} log lines"
    )


if __name__ == "__main__":
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        main()
    print(output.getvalue(), end="")
    clean = TOKEN not in output.getvalue()
    print(f"\n{sum(results)} of {len(results)} checks passed")
    sys.exit(0 if all(results) and clean else 1)
