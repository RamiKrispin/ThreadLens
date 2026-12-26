"""Reads your real account twice, as the notebooks do and through the SDK, and compares.

It only reads. It needs THREADS_API_KEY, sends the token only to Threads, and never prints or
saves it, nor the text of your posts. The notebook side below is the notebooks' own code,
without the charts, and uses nothing from the SDK.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from itertools import islice
from typing import Any, NamedTuple

import pandas as pd

from threads_analytics import (
    AccountInsights,
    Post,
    PostInsights,
    PostKpis,
    ThreadsClient,
    account_rates,
    compare_periods,
    compare_with_typical,
    daily_views,
    post_kpis,
    posts_per_week,
    thread_kpis,
)
from threads_analytics.models import PACIFIC

DAYS, WEEKS, LISTED, WITH_STATS = 30, 12, 100, 21
COUNTS = ["views", "likes", "replies", "reposts", "quotes", "clicks"]
ENGAGEMENT = ["likes", "replies", "reposts", "quotes"]
POST_COUNTS = ["views", "likes", "replies", "reposts", "quotes", "shares"]
ATTEMPTS = 3

Fetch = Callable[..., dict[str, Any]]


class Rounded(NamedTuple):
    """A number that a notebook rounds. The SDK's number must round to it."""

    value: float | None
    digits: int


class NotebookError(Exception):
    pass


def fetch_from_threads(path: str, **params: Any) -> dict[str, Any]:
    """The notebooks' request. Errors never show the address, because it holds the token."""
    token = os.environ["THREADS_API_KEY"].strip()
    query = urllib.parse.urlencode({"access_token": token, **params})
    problem = ""
    try:
        url = f"https://graph.threads.com/v1.0/{path}?{query}"
        with urllib.request.urlopen(url, timeout=20) as response:
            body: dict[str, Any] = json.load(response)
            return body
    except urllib.error.HTTPError as err:
        problem = f"HTTP {err.code}"
    except (urllib.error.URLError, TimeoutError, ValueError) as err:
        problem = type(err).__name__
    raise NotebookError(f"{path.split('/')[-1]}: {problem}")


class Notebooks:
    """What the four notebooks calculate."""

    def __init__(self, fetch: Fetch) -> None:
        self.get = fetch
        self.account: dict[str, Any] = fetch(
            "me", fields="id,username,name,threads_biography,is_verified"
        )

    def posts(self, path: str = "me/threads", most: int = LISTED, **window: int) -> list[Any]:
        fields = "id,timestamp,media_type,text,topic_tag,permalink,root_post,replied_to"
        if path == "me/threads":
            fields = fields.removesuffix(",root_post,replied_to")
        posts: list[Any] = []
        after, seen = None, set()
        while len(posts) < most:
            params = {"fields": fields, "limit": min(100, most - len(posts)), **window}
            page = self.get(path, **params, **({"after": after} if after else {}))
            posts += page.get("data", [])
            after = page.get("paging", {}).get("cursors", {}).get("after")
            if not page.get("data") or not after or after in seen:
                break
            seen.add(after)
        return posts

    def post_stats(self, post_ids: Iterable[str]) -> pd.DataFrame:
        rows = []
        for post_id in post_ids:
            data = self.get(f"{post_id}/insights", metric=",".join(POST_COUNTS)).get("data", [])
            values = {m["name"]: m["values"][0].get("value") for m in data if m.get("values")}
            rows.append({"id": post_id, **{name: values.get(name) for name in POST_COUNTS}})
        table = pd.DataFrame(rows, columns=["id", *POST_COUNTS])
        return table.astype(dict.fromkeys(POST_COUNTS, "Int64")).set_index("id")

    def account_stats(self, metrics: list[str], **window: int) -> dict[str, Any]:
        path = f"{self.account['id']}/threads_insights"
        data = self.get(path, metric=",".join(metrics), **window).get("data", [])
        for item in data:
            if "since" in window and "values" in item:
                item["values"] = [
                    v
                    for v in item["values"]
                    if window["since"] <= pd.Timestamp(v["end_time"]).timestamp() < window["until"]
                ]
        return {item["name"]: item for item in data}

    @staticmethod
    def total(item: Any) -> Any:
        if item is None:
            return None
        if "total_value" in item:
            return item["total_value"].get("value")
        if "link_total_values" in item:
            return sum(link["value"] for link in item["link_total_values"])
        return sum(v["value"] for v in item["values"]) if item.get("values") else None

    def followers(self, breakdown: str) -> tuple[Any, dict[str, int]]:
        path = f"{self.account['id']}/threads_insights"
        followers = self.total(self.account_stats(["followers_count"]).get("followers_count"))
        data = self.get(path, metric="follower_demographics", breakdown=breakdown).get("data", [])
        return followers, {
            ", ".join(result["dimension_values"]): result["value"]
            for item in data
            for part in item.get("total_value", {}).get("breakdowns", [])
            for result in part.get("results", [])
        }


def percent(part: Any, whole: Any, digits: int, scale: int = 100) -> Rounded:
    if part is None or whole is None or pd.isna(part) or pd.isna(whole) or not whole:
        return Rounded(None, digits)
    return Rounded(round(scale * float(part) / float(whole), digits), digits)


def matches(notebook: Any, sdk: Any) -> bool:
    if isinstance(notebook, Rounded):
        if notebook.value is None or sdk is None:
            return notebook.value is None and sdk is None
        return bool(abs(notebook.value - sdk) <= 0.5 * 10**-notebook.digits + 1e-9)
    return bool(notebook == sdk)


def differences(notebook: Mapping[str, Any], sdk: Mapping[str, Any]) -> list[str]:
    absent = object()
    return [
        name
        for name in {**notebook, **sdk}
        if not matches(notebook.get(name, absent), sdk.get(name, absent))
    ]


def times(rate: float | None, scale: int = 100) -> float | None:
    return None if rate is None else scale * rate


class Comparison:
    def __init__(self, client: ThreadsClient, fetch: Fetch, now: datetime) -> None:
        self.client = client
        self.notebooks = Notebooks(fetch)
        self.now = now.replace(microsecond=0)
        self.results: list[bool] = []

    def report(self, name: str, passed: bool, shown: str) -> None:
        self.results.append(passed)
        print(f"  {'PASS' if passed else 'FAIL'}  {name}: {shown}", flush=True)

    def same(
        self,
        name: str,
        notebook: Callable[[], Mapping[str, Any]],
        sdk: Callable[[], Mapping[str, Any]],
        shown: Callable[[Mapping[str, Any]], str],
    ) -> None:
        """Numbers can change between two reads, so a difference is read again."""
        for attempt in range(1, ATTEMPTS + 1):
            theirs, ours = notebook(), sdk()
            different = differences(theirs, ours)
            if not different:
                again = f" (equal at read {attempt})" if attempt > 1 else ""
                empty = not theirs
                text = "nothing to compare" if empty else f"{len(theirs)} values equal{again}"
                self.report(name, not empty, text if empty else f"{text}. {shown(ours)}")
                return
        print(f"        {len(different)} of {len(theirs)} values differ, for example:")
        for key in different[:5]:
            print(f"        {key}: notebook {theirs.get(key)}, SDK {ours.get(key)}")
        self.report(name, False, f"still different after {ATTEMPTS} reads")

    def ago(self, days: int) -> datetime:
        return self.now - timedelta(days=days)

    def window(self, since: datetime, until: datetime) -> dict[str, int]:
        return {"since": int(since.timestamp()), "until": int(until.timestamp())}

    def run(self) -> bool:
        parts = (self.profile, self.posts, self.periods, self.weeks, self.audience, self.thread)
        for part in parts:
            print(f"\n{(part.__doc__ or '').rstrip('.')}")
            try:
                part()
            except Exception as err:  # one failed part must not hide the others
                self.report("could not be compared", False, f"{type(err).__name__}: {err}")
        print(f"\n{sum(self.results)} of {len(self.results)} comparisons passed")
        print(f"{self.client.requests_sent} requests through the SDK")
        return all(self.results)

    def profile(self) -> None:
        """Profile."""
        mine = self.client.me()
        self.same(
            "account",
            lambda: self.notebooks.account,
            lambda: {
                "id": mine.id,
                "username": mine.username,
                "name": mine.name,
                "threads_biography": mine.biography,
                "is_verified": mine.is_verified,
            },
            lambda _: "ID, names, bio and verification",
        )

    def posts(self) -> None:
        """Posts, their stats and KPIs (explore_threads_api, track_posts)."""
        raw = self.notebooks.posts()
        posts = list(islice(self.client.iter_posts(page_size=100), LISTED))
        self.same(
            "posts listed",
            lambda: {
                p["id"]: (
                    pd.Timestamp(p["timestamp"]),
                    p.get("media_type"),
                    p.get("text"),
                    p.get("topic_tag"),
                )
                for p in raw
            },
            lambda: {p.id: (p.published_at, p.media_type, p.text, p.topic_tag) for p in posts},
            lambda _: "ID, time, type, text and topic",
        )
        times_ = pd.Series(1, index=pd.to_datetime([p["timestamp"] for p in raw], utc=True))
        weekly = times_.resample("W-MON", label="left", closed="left").size()
        self.same(
            "posts per week",
            lambda: {f"{week:%Y-%m-%d}": int(count) for week, count in weekly.items()},
            lambda: {f"{w.week_start}": w.posts for w in posts_per_week(posts)},
            lambda found: ", ".join(str(count) for count in found.values()),
        )

        own = [post for post in posts if not post.is_repost][:WITH_STATS]
        latest: dict[str, Any] = {}

        def notebook() -> dict[str, Any]:
            table = latest["table"] = self.notebooks.post_stats(p.id for p in own)
            found: dict[str, Any] = {}
            for post_id, row in table.iterrows():
                read = {n: None if pd.isna(row[n]) else int(row[n]) for n in POST_COUNTS}
                found |= {f"{post_id} {n}": value for n, value in read.items()}
                shared = row["reposts"] + row["quotes"]
                for label, part in (
                    ("engagement %", row["replies"] + shared),
                    ("engagement % with API likes", row["likes"] + row["replies"] + shared),
                    ("conversation %", row["replies"]),
                    ("amplification %", shared),
                ):
                    found[f"{post_id} {label}"] = percent(part, row["views"], 2)
            return found

        def sdk() -> dict[str, Any]:
            batch = self.client.post_insights_many(own)
            latest["readings"] = batch.insights
            found: dict[str, Any] = {}
            for reading in batch.insights:
                kpis = post_kpis(reading)
                with_likes = post_kpis(reading, use_api_likes=True).engagement_rate
                found |= {f"{reading.post_id} {n}": reading.count(n) for n in POST_COUNTS}
                found |= {
                    f"{reading.post_id} engagement %": times(kpis.engagement_rate),
                    f"{reading.post_id} engagement % with API likes": times(with_likes),
                    f"{reading.post_id} conversation %": times(kpis.conversation_rate),
                    f"{reading.post_id} amplification %": times(kpis.amplification_rate),
                }
            return found

        self.same("stats and KPIs per post", notebook, sdk, lambda _: f"{len(own)} posts")
        if len(own) > 1 and len(latest["readings"]) == len(own):
            self.typical(own, latest["table"], latest["readings"])

    def typical(
        self, own: list[Post], table: pd.DataFrame, readings: tuple[PostInsights, ...]
    ) -> None:
        table = table.assign(engagements=table["replies"] + table["reposts"] + table["quotes"])
        names = ("views", "engagements")
        numbers = table[list(names)].astype("Float64")
        rest = numbers.iloc[1:].median()
        kpis: list[PostKpis] = [post_kpis(reading) for reading in readings]
        ours = compare_with_typical(kpis[0], kpis[1:])
        self.same(
            "newest post against your usual post",
            lambda: {
                **{f"typical {n}": float(rest[n]) for n in names},
                **{f"times typical {n}": percent(numbers[n].iloc[0], rest[n], 1, 1) for n in names},
            },
            lambda: {
                **{f"typical {n}": ours.typical[n] for n in names},
                **{f"times typical {n}": ours.times_typical[n] for n in names},
            },
            lambda found: f"typical views {found['typical views']:,.0f}",
        )
        rounded = (100 * table["engagements"] / table["views"].where(table["views"] > 0)).round(2)
        notebook = rounded.iloc[1:].median()
        sdk = times(ours.typical["engagement_rate"])
        if sdk is not None and not pd.isna(notebook):
            self.report(
                "typical engagement rate, known difference",
                abs(float(notebook) - sdk) <= 0.005 + 1e-9,
                f"notebook {float(notebook):.2f}%, which rounds each post first. SDK {sdk:.4f}%",
            )

    def periods(self) -> None:
        """Account, this period and the one before (profile_stats, explore_threads_api)."""
        now, middle, start = self.now, self.ago(DAYS), self.ago(2 * DAYS)
        latest: dict[str, tuple[AccountInsights, AccountInsights]] = {}
        raw: dict[str, Any] = {}

        def notebook() -> dict[str, Any]:
            raw["current"] = self.notebooks.account_stats(COUNTS, **self.window(middle, now))
            raw["previous"] = self.notebooks.account_stats(COUNTS, **self.window(start, middle))
            found: dict[str, Any] = {}
            total = self.notebooks.total
            sums = {k: {n: total(raw[k].get(n)) for n in COUNTS} for k in ("current", "previous")}
            for n in COUNTS:
                new, old = sums["current"][n], sums["previous"][n]
                known = new is not None and old is not None
                change = new - old if known else None
                found |= {f"{n} now": new, f"{n} before": old, f"{n} change": change}
                found[f"{n} change %"] = percent(change, old, 1)
                if n != "views":
                    for k in sums:
                        key = f"{n} per 1,000 views, {k}"
                        found[key] = percent(sums[k][n], sums[k]["views"], 2, 1000)
            return found

        def sdk() -> dict[str, Any]:
            current = self.client.account_insights(since=middle, until=now)
            previous = self.client.account_insights(since=start, until=middle)
            latest["both"] = (previous, current)
            compared = compare_periods(current, previous)
            rates = {"current": account_rates(current), "previous": account_rates(previous)}
            found: dict[str, Any] = {}
            for n in COUNTS:
                c = compared.change(n)
                found |= {f"{n} now": c.current, f"{n} before": c.previous}
                found |= {f"{n} change": c.change, f"{n} change %": times(c.change_rate)}
                if n != "views":
                    for k, rate in rates.items():
                        found[f"{n} per 1,000 views, {k}"] = rate.per_1000_views[n]
            return found

        def totals(found: Mapping[str, Any]) -> str:
            return ", ".join(f"{found[f'{n} now']} {n}" for n in COUNTS)

        self.same("totals, changes and rates", notebook, sdk, totals)

        previous, current = latest["both"]
        values = [
            v for k in ("previous", "current") for v in raw[k].get("views", {}).get("values", [])
        ]
        index = pd.to_datetime([v["end_time"] for v in values], utc=True)
        daily = pd.Series([v["value"] for v in values], index=index).sort_index()
        average = daily.rolling("7D", min_periods=7).mean()
        ours = daily_views(previous, current)
        self.same(
            "views by day and 7-day average",
            lambda: {
                **{f"{day}": int(count) for day, count in daily.items()},
                **{
                    f"{day} average": Rounded(None if pd.isna(mean) else float(mean), 6)
                    for day, mean in average.items()
                },
            },
            lambda: {
                **{f"{pd.Timestamp(d.end_time)}": d.views for d in ours},
                **{f"{pd.Timestamp(d.end_time)} average": d.average_7_days for d in ours},
            },
            lambda _: f"{len(ours)} days, none twice",
        )
        links = pd.DataFrame(
            raw["current"].get("clicks", {}).get("link_total_values", []),
            columns=["link_url", "value"],
        )
        by_link = links.groupby("link_url")["value"].sum()
        if len(by_link) or current.clicks_by_link:
            self.same(
                "clicks per link",
                lambda: {str(url): int(count) for url, count in by_link.items()},
                lambda: {link.url: link.clicks.value for link in current.clicks_by_link},
                lambda found: f"{sum(found.values()):,} clicks",
            )
        self.days(middle, current)

    def days(self, since: datetime, current: AccountInsights) -> None:
        """The extra day in the explore notebook, and what Meta's timestamp means."""
        path = f"{self.notebooks.account['id']}/threads_insights"
        data = self.notebooks.get(path, metric="views", **self.window(since, self.now))["data"]
        received = [pd.Timestamp(v["end_time"]) for v in data[0]["values"]]
        kept = [day.end_time for day in current.views_by_day]
        extra = [day for day in received if day not in kept]
        self.report(
            "extra day in explore_threads_api, known difference",
            len(extra) <= 1 and all(day < since for day in extra),
            f"Threads sent {len(received)} days for {DAYS}. The SDK leaves out {len(extra)}, "
            "which began before the period",
        )
        midnight = self.now.astimezone(PACIFIC).replace(hour=0, minute=0, second=0)
        stamps = {day.astimezone(PACIFIC).strftime("%H:%M") for day in kept}
        self.report(
            "days are stamped with their start",
            stamps == {"00:00"} and kept[-1] == midnight,
            f"the last one is {kept[-1].astimezone(PACIFIC):%Y-%m-%d %H:%M} Pacific, today's start",
        )

    def weeks(self) -> None:
        """Engagement by week (profile_stats)."""
        spans = [(self.ago(7 * n), self.ago(7 * (n - 1))) for n in range(WEEKS, 0, -1)]

        def notebook() -> dict[str, Any]:
            found: dict[str, Any] = {}
            for since, until in spans:
                stats = self.notebooks.account_stats(ENGAGEMENT, **self.window(since, until))
                total = self.notebooks.total
                found |= {f"{since:%b %d} {n}": total(stats.get(n)) for n in ENGAGEMENT}
            return found

        def sdk() -> dict[str, Any]:
            found: dict[str, Any] = {}
            for since, until in spans:
                stats = self.client.account_insights(since=since, until=until, metrics=ENGAGEMENT)
                found |= {f"{since:%b %d} {n}": stats.count(n) for n in ENGAGEMENT}
            return found

        self.same("weekly totals", notebook, sdk, lambda _: f"{WEEKS} weeks")

    def audience(self) -> None:
        """Followers (follower_demographics)."""
        for breakdown in ("country", "city", "age", "gender"):

            def notebook(breakdown: str = breakdown) -> dict[str, Any]:
                followers, groups = self.notebooks.followers(breakdown)
                everyone = max(followers or 0, sum(groups.values()), 1)
                found: dict[str, Any] = {"followers": followers}
                found["covered %"] = percent(sum(groups.values()), followers, 1)
                for group, count in groups.items():
                    found |= {group: count, f"{group} %": percent(count, everyone, 1)}
                return found

            def sdk(breakdown: str = breakdown) -> dict[str, Any]:
                read = self.client.follower_demographics(breakdown)
                found: dict[str, Any] = {"followers": read.followers.value}
                found["covered %"] = times(read.covered_share)
                for group in read.groups:
                    found |= {group.code: group.followers, f"{group.code} %": times(group.share)}
                return found

            self.same(
                breakdown,
                notebook,
                sdk,
                lambda found: f"{found['followers']} followers, {found['covered %']:.1f}% covered",
            )

    def thread(self) -> None:
        """Multi-part thread (track_posts)."""
        posts = {post.id: post for post in islice(self.client.iter_posts(page_size=100), LISTED)}
        replies = islice(self.client.iter_replies(page_size=100), 2 * LISTED)
        root = next((posts[r.replied_to_id] for r in replies if r.replied_to_id in posts), None)
        if root is None:
            print("  SKIP  no recent post that you continued with a reply")
            return
        end = min(root.published_at + timedelta(hours=24), self.now)
        window = self.window(root.published_at, end)

        def notebook() -> dict[str, Any]:
            found = self.notebooks.posts("me/replies", 10**6, **window)
            replies = sorted(found, key=lambda p: p["timestamp"])
            parts, used = [root.id], {root.id}
            while following := next(
                (
                    p["id"]
                    for p in replies
                    if p["id"] not in used and (p.get("replied_to") or {}).get("id") == parts[-1]
                ),
                None,
            ):
                parts.append(following)
                used.add(following)
            table = self.notebooks.post_stats(parts)
            result: dict[str, Any] = {"replies": table["replies"].iloc[0]}
            result |= {n: table[n].sum(skipna=False) for n in ("reposts", "quotes")}
            for number, (part, views) in enumerate(table["views"].items(), 1):
                share = percent(views, table["views"].iloc[0], 1)
                result |= {f"part {number}": part, f"part {number} views": views}
                result[f"part {number} % of part 1"] = share
            return result

        def sdk() -> dict[str, Any]:
            thread = self.client.get_thread(root)
            whole = thread_kpis(thread, self.client.post_insights_many(thread.parts).insights)
            result: dict[str, Any] = {"replies": whole.replies}
            result |= {"reposts": whole.reposts, "quotes": whole.quotes}
            for part in whole.parts:
                name = f"part {part.part}"
                result |= {name: part.post_id, f"{name} views": part.views}
                result[f"{name} % of part 1"] = times(part.share_of_first)
            return result

        self.same("parts and totals", notebook, sdk, lambda found: f"{(len(found) - 3) // 3} parts")


def main() -> int:
    warnings.simplefilter("ignore")
    started = time.monotonic()
    with ThreadsClient.from_env() as client:
        passed = Comparison(client, fetch_from_threads, datetime.now(UTC)).run()
    print(f"Took {time.monotonic() - started:.0f} seconds")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
