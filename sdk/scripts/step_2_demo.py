"""Shows what step 2 can do, against the simulated API. Each line is checked, not only printed."""

from __future__ import annotations

import sys
import warnings
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "tests"))

from fake_api import NOW, TOKEN, FakeThreads, error, make_post, make_reply

from threads_analytics import (
    InvalidRequestError,
    MetricValue,
    PostInsights,
    account_rates,
    compare_periods,
    compare_with_typical,
    daily_views,
    growth,
    post_kpis,
    post_milestones,
    thread_kpis,
    to_dataframe,
)
from threads_analytics.models import POST_METRICS

DAY = timedelta(days=1)
results: list[bool] = []


def check(name: str, passed: bool, shown: object) -> None:
    results.append(passed)
    print(f"  {'PASS' if passed else 'FAIL'}  {name}: {shown}")


def percent(rate: float | None) -> str:
    return "missing" if rate is None else f"{100 * rate:.2f}%"


def posts() -> None:
    print("Stats of posts")
    api = FakeThreads()
    second, third = (make_post(n)["id"] for n in (2, 3))
    api.stats[second] = {"views": 0, "likes": 0, "replies": 0, "reposts": 0, "quotes": 0}
    api.failures[third] = error(400, 100, "Does not exist", error_subcode=33)
    with api.client() as client, warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        batch = client.post_insights_many(client.iter_posts())
    one, two = batch.insights[:2]
    views = one.count("views")
    check("stats of a post", views == 1000, f"{views} views, {one.count('replies')} replies")
    check("likes warning", len(caught) == 1, caught[0].message if caught else "none")
    shown = f"views={two.count('views')}, shares={two.count('shares')}"
    check("zero and missing", (two.count("views"), two.count("shares")) == (0, None), shown)
    failure = batch.failures[0]
    counts = (len(batch.insights), len(batch.failures))
    check("one failed post", counts == (6, 1), f"{counts[0]} read, 1 failed: {failure.message}")

    print("\nMulti-part thread")
    api = FakeThreads()
    api.replies = [make_reply(4, 5, 6), make_reply(5, 6, 6), make_reply(3, 900, 901)]
    api.stats = {
        make_post(n)["id"]: {"views": v, "replies": 3, "reposts": 4, "quotes": 1}
        for n, v in ((6, 1000), (5, 400), (4, 300))
    }
    with api.client() as client:
        thread = client.get_thread(make_post(6)["id"])
        whole = thread_kpis(thread, client.post_insights_many(thread.parts).insights)
    shares = [part.share_of_first for part in whole.parts]
    check("parts in order", shares == [1, 0.4, 0.3], ", ".join(map(percent, shares)))
    shown = f"{whole.replies} replies, {whole.reposts} reposts, {whole.quotes} quotes"
    check("totals", (whole.replies, whole.reposts, whole.quotes) == (3, 12, 3), shown)


def account() -> None:
    print("\nAccount")
    api = FakeThreads()
    with api.client() as client:
        now = client.account_insights(since=NOW - 7 * DAY)
        before = client.account_insights(since=NOW - 14 * DAY, until=NOW - 7 * DAY)
        followers = client.follower_count()
        country = client.follower_demographics("country", followers=followers)
        reason = ""
        try:
            client.account_insights(since=NOW - 800 * DAY)
        except InvalidRequestError as err:
            reason = str(err)
    days = [day.pacific_date for day in (*before.views_by_day, *now.views_by_day)]
    check("no day counted twice", len(set(days)) == len(days) == 14, f"{days[0]} to {days[-1]}")
    links = now.clicks_by_link
    shown = ", ".join(f"{link.url} {link.clicks.value}" for link in links)
    check("clicks per link", now.count("clicks") == 42 and len(links) == 2, shown)
    likes = compare_periods(now, before).change("likes")
    shown = f"{likes.current} against {likes.previous}, {percent(likes.change_rate)} more"
    check("compared with the week before", likes.change == 7, shown)
    rate = account_rates(now).per_1000_views["replies"]
    expected = 1000 * (now.count("replies") or 0) / (now.count("views") or 1)
    check("replies per 1,000 views", rate == expected, f"{rate:.2f}")
    average = daily_views(before, now)[-1].average_7_days
    check("7-day average", average == (now.count("views") or 0) / 7, f"{average:.1f} views a day")
    top = country.groups[0]
    shown = f"{top.name} {percent(top.share)}, {percent(country.covered_share)} covered"
    check("followers by country", (top.share, country.covered_share) == (0.4, 0.72), shown)
    check("period too long ago", "last 2 years" in reason, reason)


def kpis() -> None:
    print("\nKPIs")

    def reading(hours: float, views: int, number: int = 1) -> PostInsights:
        numbers = {"views": views, "likes": 40, "replies": 5, "reposts": 3, "quotes": 2}
        return PostInsights(
            account_id="100",
            post_id=make_post(number)["id"],
            observed_at=NOW + timedelta(hours=hours - 1),
            metrics={name: MetricValue.from_raw(numbers.get(name)) for name in POST_METRICS},
        )

    api = FakeThreads()
    with api.client() as client:
        post = client.get_post(make_post(1)["id"])
    result = post_kpis(reading(24, 1000))
    shown = f"{result.engagements} engagements, {percent(result.engagement_rate)} of views"
    check("without likes", result.engagement_rate == 0.01, shown)
    result = post_kpis(reading(24, 1000), app_likes=90)
    shown = f"{result.engagements} engagements, {percent(result.engagement_rate)} of views"
    check("with likes from the app", result.engagement_rate == 0.1, shown)
    rate = post_kpis(reading(24, 0)).engagement_rate
    check("no views, no rate", rate is None, percent(rate))
    others = [post_kpis(reading(24, views, n)) for n, views in ((2, 400), (3, 500), (4, 900))]
    times = compare_with_typical(post_kpis(reading(24, 1000)), others).times_typical["views"]
    check("against your usual post", times == 2, f"{times}x the usual views")
    change = growth(reading(24, 1000), reading(26, 1500))
    check("growth", change.views_per_hour == 250, f"{change.views_per_hour} views per hour")
    result2 = post_milestones(post, [reading(24.2, 1000), reading(100, 4000)], now=NOW + 5 * DAY)
    shown = ", ".join(f"{m.label} {m.views or m.status.value}" for m in result2.milestones)
    found = [m.status.value for m in result2.milestones]
    check("same age", found == ["missed"] * 3 + ["measured", "missed", "not_yet"], shown)
    share = result2.first_24h_share_of_views
    check("first 24 hours", share == 0.25, f"{percent(share)} of all views so far")

    print("\nTables")
    table = to_dataframe([reading(24, 1000), reading(25, 1200)])
    shown = f"{len(table)} rows, views is {table['views'].dtype}"
    check("pandas", len(table) == 2 and str(table["views"].dtype) == "Int64", shown)
    empty = table["shares"].isna().all()
    check("missing in a table", bool(empty), f"shares: {table['shares'].tolist()}")


def token() -> None:
    print("\nToken safety")
    api = FakeThreads()
    links = [{"value": 1, "link_url": f"https://example.com/?access_token={TOKEN}"}]
    api.account_items = {"clicks": {"link_total_values": links}}
    with api.client() as client:
        stats = client.account_insights(since=NOW - DAY)
        text = repr(stats) + str(stats.link_rows()) + repr(client.follower_count())
    check("token stays hidden", TOKEN not in text, stats.clicks_by_link[0].url)


if __name__ == "__main__":
    warnings.simplefilter("ignore")
    posts()
    account()
    kpis()
    token()
    print(f"\n{sum(results)} of {len(results)} checks passed")
    sys.exit(0 if all(results) else 1)
