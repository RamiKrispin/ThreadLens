"""A simulated Threads API. All data is made up, and nothing touches the network."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx

from threads_analytics import ThreadsClient

NOW = datetime(2026, 12, 25, 18, tzinfo=UTC)
TOKEN = "THfake/made+up=token&1234567890"
"""Includes characters that change when they are put in a URL."""

NEW_TOKEN = "THfake/refreshed+token=0987654321"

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


def make_reply(number: int, replied_to: int, root: int, **changes: Any) -> dict[str, Any]:
    """Your own reply. The numbers work like those of make_post."""
    links = {
        "root_post": {"id": make_post(root)["id"]},
        "replied_to": {"id": make_post(replied_to)["id"]},
    }
    return make_post(number, **{**links, **changes})


def make_stats(number: int) -> dict[str, Any]:
    """The made-up stats of a post."""
    return {
        "views": 1000 * number,
        "likes": 2 * number,
        "replies": 5 * number,
        "reposts": 3 * number,
        "quotes": 2,
        "shares": 10 * number,
    }


def lifetime(name: str, *values: Any) -> dict[str, Any]:
    """One post metric as Threads returns it."""
    return {
        "name": name,
        "period": "lifetime",
        "values": [{"value": value} for value in values],
        "title": name.title(),
        "description": "Example",
        "id": f"1/insights/{name}/lifetime",
    }


def views_on(day: datetime) -> int:
    """The made-up account views of one day."""
    return 100 + 10 * (day.toordinal() % 9)


DEMOGRAPHICS: dict[str, dict[tuple[str, ...], int]] = {
    "country": {("IN",): 120, ("US",): 200, ("XX",): 40},
    "city": {("New York", "New York"): 60, ("London", "England"): 50},
    "age": {("25-34",): 300, ("18-24",): 100, ("65+",): 102},
    "gender": {("F",): 150, ("M",): 300, ("U",): 50},
}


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
        self.replies: list[Any] = []
        self.stats: dict[str, dict[str, Any]] = {}
        """Stats by post ID that replace the made-up ones. None leaves a metric out."""
        self.failures: dict[str, Reply] = {}
        """Permanent failures of the stats of a post, by post ID."""
        self.refused: set[str] = set()
        """Metrics that make Threads refuse a request."""
        self.account_items: dict[str, dict[str, Any]] = {}
        """Account metrics that replace the made-up ones, without their name."""
        self.followers: int | None = 500
        self.demographics = {name: dict(groups) for name, groups in DEMOGRAPHICS.items()}
        self.token_info: dict[str, Any] | None = {
            "type": "USER",
            "application": "Example app",
            "data_access_expires_at": int((NOW + timedelta(days=80)).timestamp()),
            "expires_at": int((NOW + timedelta(days=50)).timestamp()),
            "is_valid": True,
            "issued_at": int((NOW - timedelta(days=10)).timestamp()),
            "scopes": ["threads_basic", "threads_manage_insights", "threads_read_replies"],
            "user_id": "100",
        }
        """None makes Threads refuse to describe the token."""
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
            "/v1.0/debug_token": self._debug_token,
            "/refresh_access_token": self._refresh,
            "/v1.0/me/threads": self._list,
            "/v1.0/me/replies": self._list,
            "/v1.0/100/threads_insights": self._account_stats,
        }
        if request.url.path.endswith("/insights"):
            return self._post_stats(request)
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

    def _debug_token(self, request: httpx.Request) -> httpx.Response:
        assert request.url.params["input_token"] == TOKEN
        if self.token_info is None:
            return error(400, 100, "The user is not a tester of the app")
        return httpx.Response(200, json={"data": self.token_info})

    def _refresh(self, request: httpx.Request) -> httpx.Response:
        assert request.url.params["grant_type"] == "th_refresh_token"
        body = {"access_token": NEW_TOKEN, "token_type": "bearer", "expires_in": 60 * 86400}
        return httpx.Response(200, json=body)

    def _list(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        after = params.get("after")
        if self.pages:
            return httpx.Response(200, json=self.pages[after])
        limit, start = int(params.get("limit", 25)), int(after.split("-")[1]) if after else 0
        posts = self.replies if request.url.path.endswith("replies") else self.posts
        chosen = [p for p in posts if self._in_window(p, params)]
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

    def _refusal(self, names: list[str]) -> httpx.Response | None:
        for name in names:
            if name in self.refused:
                return error(400, 100, f"{name} is not available")
        return None

    def _post_stats(self, request: httpx.Request) -> httpx.Response:
        post_id = request.url.path.split("/")[-2]
        assert "since" not in request.url.params
        if post_id in self.failures:
            reply = self.failures[post_id]
            if isinstance(reply, Exception):
                raise reply
            return reply
        post = next((p for p in [*self.posts, *self.replies] if p["id"] == post_id), None)
        if post is None:
            return error(400, 100, "Unsupported get request", error_subcode=33)
        if post["media_type"] == "REPOST_FACADE":
            return httpx.Response(200, json={"data": []})
        names = request.url.params["metric"].split(",")
        stats = self.stats.get(post_id) or make_stats(int(post_id) - 18000000000000000)
        found = [lifetime(name, stats[name]) for name in names if stats.get(name) is not None]
        return self._refusal(names) or httpx.Response(200, json={"data": found})

    def _account_stats(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        names = params["metric"].split(",")
        if (refusal := self._refusal(names)) is not None:
            return refusal
        if int(params.get("since", self.now.timestamp())) < self.now.timestamp() - 730 * 86400:
            message = "since param is not valid. Metrics data is available for the last 2 years"
            return error(400, 100, message)
        data = []
        for name in names:
            item = self.account_items.get(name) or self._account_item(name, params)
            if item:
                about = {"name": name, "period": "day", "title": name, "description": "Example"}
                data.append({**about, "id": f"100/insights/{name}/day", **item})
        return httpx.Response(200, json={"data": data})

    def _account_item(self, name: str, params: httpx.QueryParams) -> dict[str, Any]:
        if name in ("followers_count", "follower_demographics"):
            assert "since" not in params
            assert "until" not in params
            if name == "followers_count":
                return {"total_value": {"value": self.followers}} if self.followers else {}
            results = [
                {"dimension_values": list(names), "value": count}
                for names, count in self.demographics[params["breakdown"]].items()
            ]
            keys = [params["breakdown"]]
            return {"total_value": {"breakdowns": [{"dimension_keys": keys, "results": results}]}}

        since, until = (datetime.fromtimestamp(int(params[key]), UTC) for key in ("since", "until"))
        # Like the live API, this starts with the day that was already under way at `since`.
        day = since.astimezone(ZoneInfo("America/Los_Angeles")).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        values = []
        while day < until:
            end_time = f"{day.astimezone(UTC):%Y-%m-%dT%H:%M:%S}+0000"
            values.append({"value": views_on(day), "end_time": end_time})
            day += timedelta(days=1)
        if name == "views":
            return {"values": values}
        length = max(1, round((until - since).total_seconds() / 86400))
        if name == "clicks":
            links = [
                {"value": 2 * length, "link_url": "https://example.com/b"},
                {"value": 3 * length, "link_url": "https://example.com/a?x=1"},
                {"value": length, "link_url": "https://example.com/b"},
            ]
            return {"link_total_values": links}
        # A newer period has higher numbers, so that comparisons have something to show.
        age = (self.now - until).days
        per_day = {"likes": 40, "replies": 8, "reposts": 6, "quotes": 1}[name]
        return {"total_value": {"value": length * per_day + max(0, 100 - age)}}
