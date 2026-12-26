"""A simulated Threads API. All data is made up, and nothing touches the network."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx

from threads_analytics import ThreadsClient

NOW = datetime(2026, 12, 25, 18, tzinfo=UTC)
TOKEN = "THfake/made+up=token&1234567890"
"""Includes characters that change when they are put in a URL."""

Reply = httpx.Response | Exception


def make_post(number: int, **changes: Any) -> dict[str, Any]:
    """Post 1 is the newest, and each later number is one hour older."""
    post = {
        "id": str(18000000000000000 + number),
        "timestamp": f"{NOW - timedelta(hours=number):%Y-%m-%dT%H:%M:%S}+0000",
        "media_type": "TEXT_POST",
        "username": "example_author",
        "permalink": f"https://www.threads.com/@example_author/post/P{number}",
        "shortcode": f"P{number}",
        "text": f"Example post {number}",
        "is_quote_post": False,
        "has_replies": False,
    }
    return {k: v for k, v in {**post, **changes}.items() if v is not None}


def error(
    status: int, code: int | None = None, message: str = "Example", **more: Any
) -> httpx.Response:
    headers = more.pop("headers", None)
    body = {"message": message, "type": "OAuthException", "code": code, **more}
    return httpx.Response(status, json={"error": body}, headers=headers)


class FakeThreads:
    """Answers like the live API, including paging links that contain the token."""

    def __init__(self, posts: list[Any] | None = None) -> None:
        self.posts: list[Any] = posts if posts is not None else [make_post(n) for n in range(1, 8)]
        self.requests: list[httpx.Request] = []
        self.queue: list[Reply] = []
        """Replies used before the normal ones, to simulate failures."""
        self.pages: dict[str | None, dict[str, Any]] = {}
        """Fixed page contents by cursor, to simulate unusual paging."""
        self.waits: list[float] = []
        self.now = NOW
        self.transport = httpx.MockTransport(self.handle)

    def client(self, **options: Any) -> ThreadsClient:
        settings: dict[str, Any] = {
            "http_transport": self.transport,
            "clock": lambda: self.now,
            "sleep": self.waits.append,
            "jitter": lambda: 0.0,
        }
        return ThreadsClient(TOKEN, **{**settings, **options})

    def sent(self, name: str) -> list[str | None]:
        """One parameter's value in every request so far."""
        return [request.url.params.get(name) for request in self.requests]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.method == "GET"
        assert request.url.host == "graph.threads.com"
        if self.queue:
            reply = self.queue.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        if request.url.params.get("access_token") != TOKEN:
            return error(401, 190, "Invalid OAuth access token")
        routes: dict[str, Callable[[httpx.Request], httpx.Response]] = {
            "/v1.0/me": self._me,
            "/v1.0/me/threads": self._list,
        }
        return routes.get(request.url.path, self._one)(request)

    def _me(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "100",
                "username": "example_author",
                "name": "Example Author",
                "threads_biography": "Made up",
                "is_verified": False,
            },
        )

    def _list(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        after = params.get("after")
        if self.pages:
            return httpx.Response(200, json=self.pages[after])
        limit, start = int(params.get("limit", 25)), int(after.split("-")[1]) if after else 0
        chosen = [p for p in self.posts if self._in_window(p, params)]
        body: dict[str, Any] = {"data": chosen[start : start + limit]}
        if start + limit < len(chosen):
            cursor = f"cursor-{start + limit}"
            link = {"access_token": TOKEN, "limit": limit, "after": cursor}
            body["paging"] = {
                "cursors": {"before": f"cursor-{start}", "after": cursor},
                "next": f"https://graph.threads.com/v1.0/100/threads?{urlencode(link)}",
            }
        return httpx.Response(200, json=body)

    @staticmethod
    def _in_window(post: Any, params: httpx.QueryParams) -> bool:
        if "since" not in params and "until" not in params:
            return True
        published = datetime.fromisoformat(post["timestamp"]).timestamp()
        until = float(params.get("until", "inf"))
        return float(params.get("since", 0)) <= published <= until

    def _one(self, request: httpx.Request) -> httpx.Response:
        wanted = request.url.path.rsplit("/", 1)[-1]
        for post in self.posts:
            if post["id"] == wanted:
                return httpx.Response(200, json=post)
        return error(400, 100, "Unsupported get request", error_subcode=33)
