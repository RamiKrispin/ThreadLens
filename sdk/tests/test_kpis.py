"""KPI calculations, on hand-made readings with results worked out by hand."""

from __future__ import annotations

import subprocess
import sys
from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd
import pytest
from fake_api import NOW, FakeThreads, make_post, make_reply

from threads_analytics import (
    AccountInsights,
    DailyCount,
    Demographics,
    FollowerCount,
    InvalidInputError,
    MetricStatus,
    MetricValue,
    Post,
    PostInsights,
    PostThread,
    account_rates,
    compare_periods,
    compare_with_typical,
    daily_views,
    demographics_change,
    follower_growth,
    growth,
    growth_series,
    post_kpis,
    post_milestones,
    posts_per_week,
    thread_kpis,
    to_dataframe,
    to_rows,
)
from threads_analytics.models import ACCOUNT_METRICS, POST_METRICS, FollowerGroup

DAY, HOUR = timedelta(days=1), timedelta(hours=1)


def reading(number: int = 1, at: datetime = NOW, account: str = "100", **counts: Any) -> Any:
    """A reading with the plan's example numbers. None leaves a metric out."""
    numbers = {"views": 1000, "likes": 40, "replies": 5, "reposts": 3, "quotes": 2, "shares": 9}
    numbers |= counts
    return PostInsights(
        account_id=account,
        post_id=make_post(number)["id"],
        observed_at=at,
        metrics={name: MetricValue.from_raw(numbers[name]) for name in POST_METRICS},
    )


def period(days_ago: int, days: int = 7, **counts: Any) -> AccountInsights:
    numbers = dict.fromkeys(ACCOUNT_METRICS, 0) | counts
    return AccountInsights(
        account_id="100",
        observed_at=NOW,
        since=NOW - (days_ago + days) * DAY,
        until=NOW - days_ago * DAY,
        metrics={name: MetricValue.from_raw(value) for name, value in numbers.items()},
    )


def post(number: int = 1, **changes: Any) -> Post:
    return Post.from_api(make_post(number, **changes))


# One post


def test_rates_leave_likes_out() -> None:
    kpis = post_kpis(reading(), post=post(1))
    assert (kpis.engagements, kpis.likes_from, kpis.age_hours) == (10, "none", 1.0)
    assert (kpis.engagement_rate, kpis.conversation_rate) == (0.01, 0.005)
    assert kpis.amplification_rate == 0.005


def test_likes_can_be_added() -> None:
    api = post_kpis(reading(), use_api_likes=True)
    assert (api.engagements, api.engagement_rate, api.likes_from) == (50, 0.05, "api")
    app = post_kpis(reading(likes=None), app_likes=90)
    assert (app.engagements, app.engagement_rate, app.likes_from) == (100, 0.1, "app")


@pytest.mark.parametrize("views", [0, None])
def test_no_rate_without_views(views: int | None) -> None:
    kpis = post_kpis(reading(views=views))
    assert kpis.engagements == 10
    assert (kpis.engagement_rate, kpis.conversation_rate, kpis.amplification_rate) == (None,) * 3


def test_missing_part_makes_the_kpi_missing() -> None:
    kpis = post_kpis(reading(quotes=None))
    assert (kpis.engagements, kpis.engagement_rate, kpis.amplification_rate) == (None,) * 3
    assert kpis.conversation_rate == 0.005


@pytest.mark.parametrize(
    "options", [{"app_likes": 1, "use_api_likes": True}, {"app_likes": -1}, {"post": post(2)}]
)
def test_bad_kpi_options(options: dict[str, Any]) -> None:
    with pytest.raises(InvalidInputError):
        post_kpis(reading(), **options)


# Several posts


def test_compared_with_the_usual_post() -> None:
    others = [reading(2, views=100), reading(3, views=300), reading(4, views=None), reading(1)]
    result = compare_with_typical(post_kpis(reading()), [post_kpis(r) for r in others])
    assert (result.typical["views"], result.times_typical["views"]) == (200, 5)
    assert (result.posts_measured["views"], result.posts_measured["engagements"]) == (2, 3)
    alone = compare_with_typical(post_kpis(reading()), [])
    assert alone.typical["views"] is None
    assert alone.times_typical["views"] is None


def test_comparison_needs_the_same_kind_of_numbers() -> None:
    with pytest.raises(InvalidInputError, match="likes"):
        compare_with_typical(post_kpis(reading()), [post_kpis(reading(2), app_likes=1)])
    with pytest.raises(InvalidInputError, match="accounts"):
        compare_with_typical(post_kpis(reading()), [post_kpis(reading(2, account="7"))])


def test_posts_per_week() -> None:
    times = ["2026-12-07T00:00:00+0000", "2026-12-20T23:59:59+0000", "2026-12-21T00:00:00+0000"]
    weeks = posts_per_week(post(n, timestamp=time) for n, time in enumerate(times))
    assert [(week.week_start.day, week.posts) for week in weeks] == [(7, 1), (14, 1), (21, 1)]
    weeks = posts_per_week([post(1, timestamp=times[0]), post(2, timestamp=times[2])])
    assert [week.posts for week in weeks] == [1, 0, 1]
    assert posts_per_week([]) == ()


def test_whole_thread() -> None:
    thread = PostThread(parts=(post(3), post(2), post(1)))
    readings = [reading(1, views=250), reading(3), reading(2, views=500, replies=1)]
    result = thread_kpis(thread, readings)
    assert [part.share_of_first for part in result.parts] == [1.0, 0.5, 0.25]
    assert (result.replies, result.reposts, result.quotes) == (5, 9, 6)

    result = thread_kpis(thread, readings[1:])  # part 3 could not be read
    assert [part.views for part in result.parts] == [1000, 500, None]
    assert (result.replies, result.reposts) == (5, None)
    with pytest.raises(InvalidInputError, match="first part"):
        thread_kpis(thread, readings[:1])


# The account


def test_results_per_1000_views() -> None:
    rates = account_rates(period(0, views=2000, likes=10, clicks=None)).per_1000_views
    assert (rates["likes"], rates["quotes"], rates["clicks"]) == (5.0, 0.0, None)
    assert set(account_rates(period(0)).per_1000_views.values()) == {None}


def test_period_comparison() -> None:
    result = compare_periods(
        period(0, views=150, likes=5, clicks=None), period(7, views=100, likes=0, clicks=3)
    )
    views, likes, clicks = (result.change(name) for name in ("views", "likes", "clicks"))
    assert (views.change, views.change_rate) == (50, 0.5)
    assert (likes.change, likes.change_rate) == (5, None)
    assert (clicks.current, clicks.previous, clicks.change) == (None, 3, None)


@pytest.mark.parametrize("previous", [period(6), period(7, days=6), period(0)])
def test_periods_must_be_comparable(previous: AccountInsights) -> None:
    with pytest.raises(InvalidInputError):
        compare_periods(period(0), previous)


def test_daily_views_with_average() -> None:
    def day(number: int, views: int | None) -> DailyCount:
        end = datetime.fromisoformat(f"2026-12-{number:02}T08:00:00+00:00")
        return DailyCount(end_time=end, views=MetricValue.from_raw(views))

    old = period(7).model_copy(update={"views_by_day": tuple(day(n, 10) for n in range(1, 8))})
    new = period(0).model_copy(
        update={
            "views_by_day": (day(7, 80), day(8, 10), day(9, None)),
            "observed_at": NOW + HOUR,
        }
    )
    days = daily_views(new, old)
    assert [d.pacific_date.day for d in days] == list(range(1, 10))
    assert [d.average_7_days for d in days] == [None] * 6 + [20.0, 20.0, None]
    assert daily_views() == ()


def test_average_across_a_clock_change(api: FakeThreads) -> None:
    api.now = datetime.fromisoformat("2026-11-10T00:00:00+00:00")
    with api.client() as client:
        stats = client.account_insights(since=api.now - 20 * DAY)
    days = daily_views(stats)
    assert all(day.average_7_days is not None for day in days[6:])
    assert days[12].average_7_days == sum(day.views or 0 for day in days[6:13]) / 7


# Growth


def test_growth() -> None:
    later = reading(at=NOW + 2 * HOUR, views=1500, replies=9)
    result = growth(reading(), later)
    assert (result.views_gained, result.views_per_hour) == (500, 250.0)
    assert (result.engagements_gained, result.engagements_per_hour) == (4, 2.0)
    assert result.decreased == ()


def test_decrease_is_shown_not_hidden() -> None:
    result = growth(reading(), reading(at=NOW + HOUR, views=990, replies=4))
    assert (result.views_gained, result.views_per_hour) == (-10, None)
    assert (result.engagements_gained, result.engagements_per_hour) == (-1, None)
    assert result.decreased == ("views", "replies")


def test_growth_with_a_missing_number() -> None:
    result = growth(reading(views=None), reading(at=NOW + HOUR))
    assert (result.views_gained, result.views_per_hour) == (None, None)


@pytest.mark.parametrize("later", [reading(), reading(2, at=NOW + DAY), reading(at=NOW - DAY)])
def test_growth_needs_two_readings_of_one_post(later: PostInsights) -> None:
    with pytest.raises(InvalidInputError):
        growth(reading(), later)


def test_growth_series() -> None:
    readings = [reading(at=NOW + n * HOUR, views=1000 + 10 * n) for n in (3, 0, 1, 1)]
    assert [(g.hours, g.views_gained) for g in growth_series(readings)] == [(1.0, 10), (2.0, 20)]
    assert growth_series(readings[:1]) == ()


def test_follower_growth() -> None:
    first, last = (
        FollowerCount(account_id="100", observed_at=at, followers=MetricValue.from_raw(count))
        for at, count in ((NOW - DAY, 510), (NOW, 500))
    )
    assert follower_growth(first, last).followers_gained == -10
    with pytest.raises(InvalidInputError):
        follower_growth(last, first)


def test_demographics_change() -> None:
    def groups(at: datetime, **counts: int) -> Demographics:
        return Demographics(
            account_id="100",
            observed_at=at,
            breakdown="country",
            status=MetricStatus.OK,
            groups=tuple(
                FollowerGroup(code=code, name=code, followers=count, share=count / 100)
                for code, count in counts.items()
            ),
            followers=MetricValue.from_raw(100),
        )

    first, last = groups(NOW - DAY, US=50, IN=20, FR=5), groups(NOW, US=51, IN=10, DE=5)
    changes = demographics_change(first, last)
    assert [(c.group_code, c.followers_change) for c in changes] == [("IN", -10), ("US", 1)]
    assert changes[0].share_change == pytest.approx(-0.1)
    with pytest.raises(InvalidInputError):
        demographics_change(last, first)


# Posts at the same age


def at_ages(*minutes: int) -> list[PostInsights]:
    start = post(1).published_at
    return [reading(at=start + timedelta(minutes=m), views=m) for m in minutes]


@pytest.mark.parametrize(
    ("minutes", "views"),
    [([1439], None), ([1440], 1440), ([1470], 1470), ([1471], None), ([1460, 1450], 1450)],
)
def test_24_hours_has_exact_limits(minutes: list[int], views: int | None) -> None:
    result = post_milestones(post(1), at_ages(*minutes), now=NOW + 30 * DAY)
    entry = result.milestones[3]
    assert (entry.label, entry.views) == ("24 h", views)
    assert entry.status == ("measured" if views else "missed")


def test_missed_and_not_yet() -> None:
    result = post_milestones(post(1), [], now=post(1).published_at + 6.2 * HOUR)
    assert [entry.status.value for entry in result.milestones] == ["missed"] + ["not_yet"] * 5
    assert result.latest_views is None


def test_share_of_the_first_day() -> None:
    readings = [*at_ages(1445, 2890), reading(2, at=NOW + 9 * DAY)]  # the last is another post
    result = post_milestones(post(1), readings, now=NOW + 9 * DAY)
    assert (result.latest_views, result.views_after_24h) == (2890, 1445)
    assert result.first_24h_share_of_views == 0.5
    late = post_milestones(post(1), at_ages(5000), now=NOW + 9 * DAY)
    assert (late.latest_views, late.first_24h_share_of_views) == (5000, None)


# Tables


def everything(api: FakeThreads) -> list[Any]:
    """One result of every kind, and the extra rows some of them have."""
    api.posts.append(make_post(8))
    api.replies = [make_reply(1, 2, 2)]
    with api.client() as client:
        account, posts = client.me(), list(client.iter_posts())
        thread = client.get_thread(posts[1])
        batch = client.post_insights_many([*thread.parts, posts[0], "999"])
        now, before = (
            client.account_insights(since=NOW - n * DAY, until=NOW - (n - 7) * DAY) for n in (7, 14)
        )
        followers = client.follower_count()
        people = client.follower_demographics("country", followers=followers)
    kpis = [post_kpis(stats) for stats in batch.insights]
    later = {"observed_at": NOW + DAY}
    whole = thread_kpis(thread, batch.insights)
    changed = [r.model_copy(update=later) for r in batch.insights]
    return [
        account, *posts, thread, batch, *batch.failures, now, followers, people, *kpis, whole,
        account_rates(now), compare_periods(now, before), *daily_views(before, now),
        compare_with_typical(kpis[0], kpis), *posts_per_week(posts),
        growth(batch.insights[0], changed[0]),
        follower_growth(followers, followers.model_copy(update=later)),
        *demographics_change(people, people.model_copy(update=later)),
        post_milestones(posts[1], batch.insights, now=NOW),
        *now.daily_rows(), *now.link_rows(), *whole.part_rows(),
    ]  # fmt: skip


def test_every_result_becomes_a_typed_table(api: FakeThreads) -> None:
    results = everything(api)
    allowed = (str, int, float, datetime, date, type(None))
    for result in results:
        rows = [result] if isinstance(result, dict) else to_rows(result)
        assert rows
        for row in rows:
            assert all(isinstance(value, allowed) for value in row.values()), row
        table = to_dataframe([result] if isinstance(result, dict) else result)
        assert list(table.columns) == list(rows[0])
        assert "object" not in {str(dtype) for dtype in table.dtypes}
        for column in table:
            missing = [row[str(column)] is None for row in rows]
            assert table[column].isna().tolist() == missing


def test_missing_values_in_a_table() -> None:
    table = to_dataframe([reading(1), reading(2, views=None)])
    assert table["views"].tolist()[0] == 1000
    assert table["views"].isna().tolist() == [False, True]
    assert table["views_status"].tolist() == ["ok", "missing"]
    # The type doesn't depend on whether a value is there.
    assert to_dataframe(reading(2, views=None))["views"].dtype == "Int64"
    assert table["post_id"].tolist()[0] == make_post(1)["id"]
    assert str(table["observed_at"].dtype) == "datetime64[ns, UTC]"
    assert isinstance(to_dataframe([]), pd.DataFrame)


def test_works_without_pandas(monkeypatch: pytest.MonkeyPatch) -> None:
    code = "import sys, threads_analytics; sys.exit('pandas' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0  # noqa: S603
    monkeypatch.setitem(sys.modules, "pandas", None)
    assert to_rows(reading())[0]["views"] == 1000
    with pytest.raises(ImportError, match=r"threads-analytics\[pandas\]"):
        to_dataframe(reading())
