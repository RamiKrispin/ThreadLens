"""Stats of posts and the account, and multi-part threads."""

from __future__ import annotations

import warnings
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from fake_api import NOW, TOKEN, FakeThreads, error, lifetime, make_post, make_reply, views_on
from pydantic import SecretStr

from threads_analytics import (
    AuthenticationError,
    InvalidInputError,
    InvalidRequestError,
    MetricStatus,
    NotFoundError,
    Post,
    PostInsights,
    ResponseFormatError,
    ThreadsClient,
    UnreliableMetricWarning,
)

DAY = timedelta(days=1)
P1, P2, P3 = (make_post(n)["id"] for n in (1, 2, 3))


def statuses(reading: Any) -> dict[str, str]:
    return {name: metric.status.value for name, metric in reading.metrics.items()}


# One post


def test_post_stats(api: FakeThreads) -> None:
    with api.client() as client:
        stats = client.post_insights(P2)
    assert {name: stats.count(name) for name in stats.metrics} == {
        "views": 2000, "likes": 4, "replies": 10, "reposts": 6, "quotes": 2, "shares": 20,
    }  # fmt: skip
    assert (stats.account_id, stats.post_id, stats.observed_at) == ("100", P2, NOW)
    assert api.requests[-1].url.path == f"/v1.0/{P2}/insights"


def test_likes_come_with_a_warning_once(api: FakeThreads) -> None:
    with api.client() as client:
        with pytest.warns(UnreliableMetricWarning, match="far too few likes") as caught:
            stats = client.post_insights(P1)
        assert caught[0].filename == __file__
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            client.post_insights(P1)
    assert "far too few" in stats.warnings[0]
    assert stats.to_rows()[0]["likes_reliable"] is False


def test_zero_and_missing_stay_different(api: FakeThreads) -> None:
    api.stats[P1] = {"views": 0, "likes": 1, "replies": 0}
    with api.client() as client:
        stats = client.post_insights(P1)
    assert (stats.count("views"), stats.metrics["views"].status) == (0, MetricStatus.OK)
    assert (stats.count("shares"), stats.metrics["shares"].status) == (None, MetricStatus.MISSING)


@pytest.mark.parametrize(
    "item",
    [
        lifetime("views", 1, 2),
        lifetime("views", -1),
        lifetime("views", "7"),
        lifetime("views", True),
        {"name": "views", "values": "7"},
        {"name": "views", "values": [7]},
        {"name": "views", "total_value": 7},
    ],
)
def test_unclear_values_are_invalid(api: FakeThreads, item: dict[str, Any]) -> None:
    with api.client() as client:
        client.me()
        api.queue = [httpx.Response(200, json={"data": [item, lifetime("replies", 3)]})]
        stats = client.post_insights(P1)
    assert (stats.count("views"), stats.metrics["views"].status) == (None, MetricStatus.INVALID)
    assert stats.count("replies") == 3


@pytest.mark.parametrize(
    "body",
    [{}, {"data": {}}, {"data": ["views"]}, {"data": [{}]}, {"data": [lifetime("views", 1)] * 2}],
)
def test_unknown_form_is_an_error(api: FakeThreads, body: Any) -> None:
    with api.client() as client:
        client.me()
        api.queue = [httpx.Response(200, json=body)]
        with pytest.raises(ResponseFormatError):
            client.post_insights(P1)


def test_repost_needs_no_request(api: FakeThreads) -> None:
    api.posts = [make_post(1, media_type="REPOST_FACADE")]
    with api.client() as client:
        post = client.get_post(P1)
        client.me()
        sent = client.requests_sent
        stats = client.post_insights(post)
        assert client.requests_sent == sent
        by_id = client.post_insights(P1)
    assert set(statuses(stats).values()) == {"not_applicable"}
    assert set(statuses(by_id).values()) == {"missing"}


def test_one_refused_metric_does_not_hide_the_others(api: FakeThreads) -> None:
    api.refused = {"shares"}
    with api.client() as client:
        stats = client.post_insights(P1)
    assert statuses(stats)["shares"] == "unsupported"
    assert "not available" in stats.reasons["shares"]
    assert stats.count("views") == 1000


@pytest.mark.parametrize("bad", ["", "me", "1/2", 5, None])
def test_bad_post(api: FakeThreads, bad: Any) -> None:
    with api.client() as client:
        with pytest.raises(InvalidInputError):
            client.post_insights(bad)
        with pytest.raises(InvalidInputError):
            client.post_insights_many([P1, bad])
    assert api.requests == []


def test_reading_can_be_saved_and_loaded(api: FakeThreads) -> None:
    with api.client() as client:
        stats, post = client.post_insights(P1), client.get_post(P1)
    assert PostInsights.model_validate_json(stats.model_dump_json()) == stats
    assert Post.model_validate_json(post.model_dump_json()) == post


# Many posts


def test_failed_post_does_not_lose_the_others(api: FakeThreads) -> None:
    api.failures[P2] = error(400, 100, "Gone", error_subcode=33)
    with api.client() as client:
        batch = client.post_insights_many([P1, P2, P3, P1])
    assert [reading.post_id for reading in batch.insights] == [P1, P3]
    (failure,) = batch.failures
    assert (failure.post_id, failure.error, failure.attempted) == (P2, "NotFoundError", True)
    assert api.sent("metric").count("views,likes,replies,reposts,quotes,shares") == 3


@pytest.mark.parametrize(
    ("reply", "name"),
    [(error(400, 190, "Expired"), "AuthenticationError"), (error(400, 4), "RateLimitError")],
)
def test_reading_stops_when_nothing_can_work(
    api: FakeThreads, reply: httpx.Response, name: str
) -> None:
    api.failures[P2] = reply
    with api.client(max_retries=0) as client:
        batch = client.post_insights_many([P1, P2, P3])
    assert [reading.post_id for reading in batch.insights] == [P1]
    assert [(f.post_id, f.error, f.attempted) for f in batch.failures] == [
        (P2, name, True),
        (P3, name, False),
    ]
    assert len(api.requests) == 3


def test_request_limit_keeps_what_was_read(api: FakeThreads) -> None:
    with api.client(max_requests=2) as client:
        batch = client.post_insights_many([P1, P2, P3])
    assert len(batch.insights) == 1
    assert {failure.error for failure in batch.failures} == {"RequestBudgetError"}


def test_two_network_failures_in_a_row_stop_the_reading(api: FakeThreads) -> None:
    ids = [make_post(n)["id"] for n in range(1, 7)]
    for number in (0, 2, 3):
        api.failures[ids[number]] = httpx.ReadTimeout("x")
    with api.client(max_retries=0) as client:
        batch = client.post_insights_many(ids)
    assert [reading.post_id for reading in batch.insights] == [ids[1]]
    assert [failure.attempted for failure in batch.failures] == [True, True, True, False, False]


def test_no_posts(api: FakeThreads) -> None:
    with api.client() as client:
        assert client.post_insights_many([]).insights == ()
        with pytest.raises(InvalidInputError):
            client.post_insights_many(P1)
    assert api.requests == []


# The account


def test_account_stats(api: FakeThreads) -> None:
    with api.client() as client:
        stats = client.account_insights(since=NOW - 3 * DAY)
    assert (stats.since, stats.until) == (NOW - 3 * DAY, NOW)
    assert stats.count("likes") == 3 * 40 + 100
    # Threads sends four days for these three. The one already under way at the start is dropped.
    assert [day.pacific_date for day in stats.views_by_day] == [
        date(2026, 12, 23), date(2026, 12, 24), date(2026, 12, 25),
    ]  # fmt: skip
    assert stats.views_by_day[0].end_time == datetime(2026, 12, 23, 8, tzinfo=UTC)
    assert stats.count("views") == sum(views_on(day.end_time) for day in stats.views_by_day)


def test_periods_in_a_row_share_no_day(api: FakeThreads) -> None:
    with api.client() as client:
        first = client.account_insights(since=NOW - 14 * DAY, until=NOW - 7 * DAY)
        second = client.account_insights(since=NOW - 7 * DAY)
        whole = client.account_insights(since=NOW - 14 * DAY)
    assert first.views_by_day + second.views_by_day == whole.views_by_day
    assert (first.count("views") or 0) + (second.count("views") or 0) == whole.count("views")


def test_days_around_a_clock_change(api: FakeThreads) -> None:
    """Summer time ended on November 1, 2026, so midnight moved from 07:00 to 08:00 UTC."""
    with api.client() as client:
        stats = client.account_insights(
            since=datetime(2026, 10, 31, tzinfo=UTC), until=datetime(2026, 11, 3, tzinfo=UTC)
        )
    assert [day.pacific_date.isoformat() for day in stats.views_by_day] == [
        "2026-10-31", "2026-11-01", "2026-11-02",
    ]  # fmt: skip
    assert [day.end_time.hour for day in stats.views_by_day] == [7, 7, 8]


def test_clicks_per_link(api: FakeThreads) -> None:
    with api.client() as client:
        stats = client.account_insights(since=NOW - DAY, metrics=["clicks"])
    assert [(link.url, link.clicks.value) for link in stats.clicks_by_link] == [
        ("https://example.com/a?x=1", 3),
        ("https://example.com/b", 3),  # listed twice by Threads, with 2 and 1
    ]
    assert (stats.count("clicks"), list(stats.metrics)) == (6, ["clicks"])


def test_no_clicks_is_zero_but_no_views_is_missing(api: FakeThreads) -> None:
    api.account_items = {"clicks": {"link_total_values": []}, "views": {"values": []}}
    with api.client() as client:
        stats = client.account_insights(since=NOW - DAY)
    assert stats.count("clicks") == 0
    assert statuses(stats)["views"] == "missing"


def test_token_in_a_shared_link_is_hidden(api: FakeThreads) -> None:
    url = f"https://example.com/?access_token={TOKEN}"
    links = [{"value": 1, "link_url": url}, {"value": 1, "link_url": f"https://x.test/{TOKEN}"}]
    api.account_items = {"clicks": {"link_total_values": links}}
    with api.client() as client:
        stats = client.account_insights(since=NOW - DAY)
    assert TOKEN not in repr(stats) + str(stats.link_rows())


END = {"end_time": "2026-12-25T08:00:00+0000"}


@pytest.mark.parametrize(
    ("values", "status", "days"),
    [
        ([{"value": 5, **END}, {"value": 5, **END}], "ok", 1),
        ([{"value": 5, **END}, {"value": 6, **END}], "invalid", 1),
        ([{"value": 5, **END}, {"value": 6}], "invalid", 1),
        ([{"value": 5, **END}, "?"], "invalid", 1),
        ([{"value": "5", **END}], "invalid", 1),
        ([END], "missing", 1),
        ("?", "invalid", 0),
        ([{"value": 5, "end_time": "2026-12-01T08:00:00+0000"}], "missing", 0),
    ],
)
def test_a_total_needs_every_day(api: FakeThreads, values: Any, status: str, days: int) -> None:
    api.account_items = {"views": {"values": values}}
    with api.client() as client:
        stats = client.account_insights(since=NOW - DAY)
    assert (statuses(stats)["views"], len(stats.views_by_day)) == (status, days)


def test_views_as_one_total(api: FakeThreads) -> None:
    """Meta documents this form as well."""
    api.account_items = {"views": {"total_value": {"value": 9}}}
    with api.client() as client:
        stats = client.account_insights(since=NOW - DAY)
    assert (stats.count("views"), stats.views_by_day) == (9, ())


def test_refused_account_metric(api: FakeThreads) -> None:
    api.refused = {"clicks"}
    with api.client() as client:
        stats = client.account_insights(since=NOW - DAY)
    assert statuses(stats)["clicks"] == "unsupported"
    assert stats.count("views") == views_on(NOW)
    assert list(stats.reasons) == ["clicks"]


def test_too_long_ago_is_refused_and_explained(api: FakeThreads) -> None:
    with api.client() as client:
        with pytest.raises(InvalidRequestError, match="last 2 years"):
            client.account_insights(since=NOW - 800 * DAY)
        sent = len(api.requests)
        with pytest.raises(InvalidInputError, match="2024-04-13"):
            client.account_insights(since=datetime(2024, 1, 1, tzinfo=UTC))
    assert len(api.requests) == sent


@pytest.mark.parametrize(
    "bad",
    [
        {"since": None},
        {"since": datetime(2026, 12, 1)},
        {"since": NOW},
        {"since": NOW - DAY, "until": NOW + DAY},
        {"since": NOW - DAY, "metrics": []},
        {"since": NOW - DAY, "metrics": "views"},
        {"since": NOW - DAY, "metrics": ["followers_count"]},
    ],
)
def test_bad_account_arguments(api: FakeThreads, bad: dict[str, Any]) -> None:
    with api.client() as client, pytest.raises(InvalidInputError):
        client.account_insights(**bad)
    assert api.requests == []


def test_expired_token_is_an_error(api: FakeThreads) -> None:
    with api.client() as client:
        client.me()
        api.queue = [error(400, 190)]
        with pytest.raises(AuthenticationError):
            client.account_insights(since=NOW - DAY)


def test_account_is_asked_once_per_token(api: FakeThreads) -> None:
    class Rotating:
        token = TOKEN

        def get_token(self) -> SecretStr:
            return SecretStr(self.token)

    tokens = Rotating()
    with ThreadsClient(tokens, http_transport=api.transport, clock=lambda: NOW) as client:
        client.follower_count()
        client.follower_count()
        assert [r.url.path for r in api.requests].count("/v1.0/me") == 1
        tokens.token = "another"
        with pytest.raises(AuthenticationError):
            client.follower_count()
    assert api.requests[-1].url.path == "/v1.0/me"


# Followers


def test_followers(api: FakeThreads) -> None:
    with api.client() as client:
        assert client.follower_count().followers.value == 500
        api.followers = None
        assert client.follower_count().followers.status is MetricStatus.MISSING


def test_countries(api: FakeThreads) -> None:
    with api.client() as client:
        result = client.follower_demographics("country")
    assert [(g.code, g.name, g.followers, g.share) for g in result.groups] == [
        ("US", "United States", 200, 0.4),
        ("IN", "India", 120, 0.24),
        ("XX", "XX", 40, 0.08),
    ]
    assert (result.covered, result.covered_share) == (360, 0.72)
    assert result.largest is not None
    assert result.largest.code == "US"


def test_other_breakdowns(api: FakeThreads) -> None:
    with api.client() as client:
        count = client.follower_count()
        sent = client.requests_sent
        city, age, gender = (
            client.follower_demographics(name, followers=count)
            for name in ("city", "age", "gender")
        )
        assert client.requests_sent == sent + 3
    assert city.groups[0].name == "New York, New York"
    assert [group.code for group in age.groups] == ["18-24", "25-34", "65+"]
    assert age.covered_share == 502 / 500  # Meta's groups can add up to more than the total
    assert age.groups[1].share == 300 / 502
    assert gender.groups[0].name == "Men"


def test_no_demographics(api: FakeThreads) -> None:
    api.demographics["age"] = {}
    with api.client() as client:
        result = client.follower_demographics("age")
        assert (result.status, result.covered, result.largest) == ("missing", None, None)
        api.refused = {"follower_demographics"}
        with pytest.raises(InvalidRequestError):
            client.follower_demographics("age")
        with pytest.raises(InvalidInputError):
            client.follower_demographics("language")


@pytest.mark.parametrize(
    "result", [{"value": 1}, {"dimension_values": ["US"]}, {"dimension_values": [1], "value": 1}, 1]
)
def test_unknown_form_of_demographics(api: FakeThreads, result: Any) -> None:
    api.account_items = {
        "follower_demographics": {"total_value": {"breakdowns": [{"results": [result]}]}}
    }
    with api.client() as client, pytest.raises(ResponseFormatError):
        client.follower_demographics("country")


# Replies and threads. A lower number is newer.


def parts(api: FakeThreads, root: int = 6, **options: Any) -> list[int]:
    with api.client() as client:
        thread = client.get_thread(make_post(root)["id"], **options)
    return [int(post.id) - 18000000000000000 for post in thread.parts]


def test_own_replies(api: FakeThreads) -> None:
    api.replies = [make_reply(1, 2, 6), make_reply(2, 6, 6)]
    with api.client() as client:
        replies = list(client.iter_replies(page_size=1))
    assert [(r.replied_to_id, r.root_id) for r in replies] == [
        (P2, make_post(6)["id"]),
        (make_post(6)["id"],) * 2,
    ]


def test_thread_in_reading_order(api: FakeThreads) -> None:
    api.replies = [
        make_reply(1, 4, 6),  # a later second reply to part 3, so not a part
        make_reply(2, 4, 6),
        make_reply(3, 900, 901),  # a reply to someone else
        make_reply(4, 5, 6),
        make_reply(5, 6, 6),
    ]
    assert parts(api) == [6, 5, 4, 2]


def test_later_replies_are_not_parts(api: FakeThreads) -> None:
    api.replies = [make_reply(1, 5, 6), make_reply(5, 6, 6)]
    assert parts(api, within=timedelta(hours=2)) == [6, 5]


def test_single_post_is_a_thread_of_one(api: FakeThreads) -> None:
    assert parts(api) == [6]


def test_new_post_needs_no_search(api: FakeThreads) -> None:
    api.posts = [make_post(0)]
    assert parts(api, 0) == [0]
    assert "/v1.0/me/replies" not in [request.url.path for request in api.requests]


def test_only_a_first_post_has_a_thread(api: FakeThreads) -> None:
    api.replies = [make_reply(1, 2, 2)]
    with api.client() as client:
        reply = next(client.iter_replies())
        with pytest.raises(InvalidInputError, match="first post"):
            client.get_thread(reply)
        with pytest.raises(InvalidInputError, match="repost"):
            client.get_thread(Post.from_api(make_post(1, media_type="REPOST_FACADE")))
        with pytest.raises(NotFoundError):
            client.get_thread("999")
        with pytest.raises(InvalidInputError):
            client.get_thread(P1, within=timedelta(0))
