"""KPI calculations. They work on results you already have and send no requests.

- Rates are fractions: 0.05 means 5%.
- A KPI is None when a number it needs is missing, or when it would divide by zero.
- Engagements are replies + reposts + quotes. Likes are left out, because Threads returns far too
  few of them for single posts. Shares are separate.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from itertools import pairwise
from statistics import median
from typing import Literal

from .errors import InvalidInputError
from .models import (
    AccountInsights,
    Demographics,
    FollowerCount,
    Post,
    PostInsights,
    PostThread,
    Row,
    ThreadsId,
    UtcDatetime,
    _Model,
)


def _ratio(part: float | None, whole: float | None) -> float | None:
    return part / whole if part is not None and whole else None


def _total(*counts: int | None) -> int | None:
    known = [count for count in counts if count is not None]
    return sum(known) if len(known) == len(counts) else None


def _gained(before: int | None, after: int | None) -> int | None:
    return after - before if before is not None and after is not None else None


def _hours(start: datetime, end: datetime) -> float:
    return (end - start).total_seconds() / 3600


def _same_account(*account_ids: str) -> None:
    if len(set(account_ids)) > 1:
        raise InvalidInputError("The results are from different accounts.")


class _Kpis(_Model):
    def to_rows(self) -> list[Row]:
        return [self.model_dump()]


class PostKpis(_Kpis):
    """The KPIs of one reading of a post, with the numbers behind them."""

    account_id: ThreadsId
    post_id: ThreadsId
    observed_at: UtcDatetime
    age_hours: float | None
    """Hours from publication to the reading, when the post was given."""
    views: int | None
    engagements: int | None
    likes_from: Literal["none", "app", "api"]
    """Which likes the engagements include."""
    engagement_rate: float | None
    """Engagements / views."""
    conversation_rate: float | None
    """Replies / views."""
    amplification_rate: float | None
    """(Reposts + quotes) / views."""


def post_kpis(
    insights: PostInsights,
    *,
    post: Post | None = None,
    app_likes: int | None = None,
    use_api_likes: bool = False,
) -> PostKpis:
    """The KPIs of one post.

    post: adds the age of the post at the time of the reading.
    app_likes: the likes you see in the Threads app, to include them in the engagements.
    use_api_likes: include the likes Threads returned, although they are far too low.
    """
    if post is not None and post.id != insights.post_id:
        raise InvalidInputError("post and insights are about different posts.")
    if app_likes is not None and use_api_likes:
        raise InvalidInputError("Use either app_likes or use_api_likes.")
    if app_likes is not None and (type(app_likes) is not int or app_likes < 0):
        raise InvalidInputError("app_likes must be a whole number, 0 or more.")
    count = insights.count
    views, replies = count("views"), count("replies")
    shared = _total(count("reposts"), count("quotes"))
    engagements = _total(replies, shared)
    likes_from: Literal["none", "app", "api"] = "none"
    if app_likes is not None:
        engagements, likes_from = _total(engagements, app_likes), "app"
    elif use_api_likes:
        engagements, likes_from = _total(engagements, count("likes")), "api"
    return PostKpis(
        account_id=insights.account_id,
        post_id=insights.post_id,
        observed_at=insights.observed_at,
        age_hours=_hours(post.published_at, insights.observed_at) if post else None,
        views=views,
        engagements=engagements,
        likes_from=likes_from,
        engagement_rate=_ratio(engagements, views),
        conversation_rate=_ratio(replies, views),
        amplification_rate=_ratio(shared, views),
    )


# Comparing posts

_COMPARED = ("views", "engagements", "engagement_rate", "conversation_rate")


class TypicalComparison(_Model):
    """A post against the median of other posts."""

    account_id: ThreadsId
    post_id: ThreadsId
    typical: Mapping[str, float | None]
    """The median per KPI."""
    times_typical: Mapping[str, float | None]
    """The post / the median. 2.0 means twice the typical number."""
    posts_measured: Mapping[str, int]
    """How many other posts have the KPI. Treat fewer than ten as a first impression."""

    def to_rows(self) -> list[Row]:
        """One row per KPI."""
        return [
            {
                "account_id": self.account_id,
                "post_id": self.post_id,
                "kpi": kpi,
                "typical": self.typical[kpi],
                "times_typical": self.times_typical[kpi],
                "posts_measured": self.posts_measured[kpi],
            }
            for kpi in self.typical
        ]


def compare_with_typical(kpis: PostKpis, others: Iterable[PostKpis]) -> TypicalComparison:
    """Compare a post with your usual post. The post itself is left out of `others`.

    Newer posts have had less time to collect views, so look at the rates before the totals.
    """
    rest = [other for other in others if other.post_id != kpis.post_id]
    _same_account(kpis.account_id, *(other.account_id for other in rest))
    if any(other.likes_from != kpis.likes_from for other in rest):
        raise InvalidInputError("Some engagements include likes and others don't.")
    typical: dict[str, float | None] = {}
    measured: dict[str, int] = {}
    for kpi in _COMPARED:
        known = [value for other in rest if (value := getattr(other, kpi)) is not None]
        typical[kpi] = float(median(known)) if known else None
        measured[kpi] = len(known)
    return TypicalComparison(
        account_id=kpis.account_id,
        post_id=kpis.post_id,
        typical=typical,
        times_typical={kpi: _ratio(getattr(kpis, kpi), typical[kpi]) for kpi in _COMPARED},
        posts_measured=measured,
    )


class WeekOfPosts(_Kpis):
    week_start: date
    """A Monday, in UTC."""
    posts: int


def posts_per_week(posts: Iterable[Post]) -> tuple[WeekOfPosts, ...]:
    """How many posts you published in each week, reposts included and empty weeks too."""
    counts: dict[date, int] = {}
    for post in posts:
        day = post.published_at.astimezone(UTC).date()
        monday = day - timedelta(days=day.weekday())
        counts[monday] = counts.get(monday, 0) + 1
    if not counts:
        return ()
    first, last = min(counts), max(counts)
    weeks = (first + timedelta(weeks=n) for n in range((last - first).days // 7 + 1))
    return tuple(WeekOfPosts(week_start=week, posts=counts.get(week, 0)) for week in weeks)


# Multi-part threads


class ThreadPart(_Model):
    part: int
    post_id: ThreadsId
    views: int | None
    share_of_first: float | None
    """Views / views of part 1. A steep drop shows where people stop reading."""


class ThreadKpis(_Model):
    """A whole thread. Views are not added up, because one person can view several parts."""

    account_id: ThreadsId
    thread_id: ThreadsId
    replies: int | None
    """Of part 1, which already covers the whole thread. It may include your own parts."""
    reposts: int | None
    quotes: int | None
    parts: tuple[ThreadPart, ...]

    def to_rows(self) -> list[Row]:
        """One row for the thread."""
        return [{**self.model_dump(exclude={"parts"}), "parts": len(self.parts)}]

    def part_rows(self) -> list[Row]:
        """One row per part."""
        return [
            {"account_id": self.account_id, "thread_id": self.thread_id, **part.model_dump()}
            for part in self.parts
        ]


def thread_kpis(thread: PostThread, readings: Iterable[PostInsights]) -> ThreadKpis:
    """The KPIs of a thread, from the stats of its parts, in any order.

    A part without a reading keeps its place, and totals that need it are None.
    """
    found = {reading.post_id: reading for reading in readings}
    first = found.get(thread.root.id)
    if first is None:
        raise InvalidInputError("The stats of the first part are needed.")
    _same_account(*(reading.account_id for reading in found.values()))

    def counts(metric: str) -> list[int | None]:
        return [found[post.id].count(metric) if post.id in found else None for post in thread.parts]

    views = counts("views")
    return ThreadKpis(
        account_id=first.account_id,
        thread_id=thread.root.id,
        replies=first.count("replies"),
        reposts=_total(*counts("reposts")),
        quotes=_total(*counts("quotes")),
        parts=tuple(
            ThreadPart(
                part=number,
                post_id=post.id,
                views=seen,
                share_of_first=_ratio(seen, views[0]),
            )
            for number, (post, seen) in enumerate(zip(thread.parts, views, strict=True), 1)
        ),
    )


# The account over time


class AccountRates(_Model):
    """Results per 1,000 views, to compare periods with different numbers of views."""

    account_id: ThreadsId
    since: UtcDatetime
    until: UtcDatetime
    views: int | None
    per_1000_views: Mapping[str, float | None]

    def to_rows(self) -> list[Row]:
        row = self.model_dump(exclude={"per_1000_views"})
        rates = {f"{name}_per_1000_views": rate for name, rate in self.per_1000_views.items()}
        return [{**row, **rates}]


def account_rates(insights: AccountInsights) -> AccountRates:
    """Likes, replies, reposts, quotes and clicks per 1,000 views."""
    views = insights.count("views")
    rates = {}
    for name in insights.metrics:
        if name != "views":
            rate = _ratio(insights.count(name), views)
            rates[name] = None if rate is None else 1000 * rate
    return AccountRates(
        account_id=insights.account_id,
        since=insights.since,
        until=insights.until,
        views=views,
        per_1000_views=rates,
    )


class MetricChange(_Model):
    metric: str
    current: int | None
    previous: int | None
    change: int | None
    change_rate: float | None
    """Change / previous. 0.5 means 50% more. None when the previous number is zero."""


class PeriodComparison(_Model):
    """A period and an earlier one of the same length."""

    account_id: ThreadsId
    current_since: UtcDatetime
    current_until: UtcDatetime
    previous_since: UtcDatetime
    previous_until: UtcDatetime
    changes: tuple[MetricChange, ...]

    def change(self, metric: str) -> MetricChange:
        for change in self.changes:
            if change.metric == metric:
                return change
        raise InvalidInputError(f"The periods don't both have {metric}.")

    def to_rows(self) -> list[Row]:
        """One row per metric."""
        periods = self.model_dump(exclude={"changes"})
        return [{**periods, **change.model_dump()} for change in self.changes]


def compare_periods(current: AccountInsights, previous: AccountInsights) -> PeriodComparison:
    """Compare a period with an earlier one. They must be equally long and must not overlap.

    A difference in length of up to an hour is accepted, for periods with a clock change.
    """
    _same_account(current.account_id, previous.account_id)
    if previous.until > current.since:
        raise InvalidInputError("The previous period must end before the current one starts.")
    lengths = (current.until - current.since, previous.until - previous.since)
    if abs(lengths[0] - lengths[1]) > timedelta(hours=1):
        raise InvalidInputError("The periods must be equally long.")
    changes = []
    for metric in current.metrics:
        if metric in previous.metrics:
            now, before = current.count(metric), previous.count(metric)
            change = _gained(before, now)
            changes.append(
                MetricChange(
                    metric=metric,
                    current=now,
                    previous=before,
                    change=change,
                    change_rate=_ratio(change, before),
                )
            )
    return PeriodComparison(
        account_id=current.account_id,
        current_since=current.since,
        current_until=current.until,
        previous_since=previous.since,
        previous_until=previous.until,
        changes=tuple(changes),
    )


class DayOfViews(_Kpis):
    account_id: ThreadsId
    end_time: UtcDatetime
    pacific_date: date
    views: int | None
    average_7_days: float | None
    """The mean of this day and the six before it, when all seven are known."""


def daily_views(*periods: AccountInsights) -> tuple[DayOfViews, ...]:
    """Views per day over one or more periods, oldest first, with a 7-day average.

    A day that is in several periods is taken from the latest reading.
    """
    _same_account(*(period.account_id for period in periods))
    days = {
        day.pacific_date: (period.account_id, day)
        for period in sorted(periods, key=lambda period: period.observed_at)
        for day in period.views_by_day
    }
    result = []
    for today in sorted(days):
        account_id, day = days[today]
        week = [days.get(today - timedelta(days=n)) for n in range(7)]
        total = _total(*(entry[1].views.value if entry else None for entry in week))
        result.append(
            DayOfViews(
                account_id=account_id,
                end_time=day.end_time,
                pacific_date=today,
                views=day.views.value,
                average_7_days=None if total is None else total / 7,
            )
        )
    return tuple(result)


# Growth between readings


class Growth(_Kpis):
    """What changed on one post between two readings."""

    account_id: ThreadsId
    post_id: ThreadsId
    observed_from: UtcDatetime
    observed_to: UtcDatetime
    hours: float
    views_gained: int | None
    engagements_gained: int | None
    views_per_hour: float | None
    engagements_per_hour: float | None
    decreased: tuple[str, ...]
    """Counts that went down, as after a removed reply or a correction by Threads. The change is
    shown as it is, and the affected hourly rate is None."""

    def to_rows(self) -> list[Row]:
        return [{**self.model_dump(), "decreased": ", ".join(self.decreased)}]


def growth(earlier: PostInsights, later: PostInsights) -> Growth:
    """The growth of one post between two readings. Engagements exclude likes."""
    _same_account(earlier.account_id, later.account_id)
    if earlier.post_id != later.post_id:
        raise InvalidInputError("The readings are about different posts.")
    hours = _hours(earlier.observed_at, later.observed_at)
    if hours <= 0:
        raise InvalidInputError("The later reading must be after the earlier one.")
    decreased = tuple(
        name
        for name in ("views", "replies", "reposts", "quotes")
        if (_gained(earlier.count(name), later.count(name)) or 0) < 0
    )
    views = _gained(earlier.count("views"), later.count("views"))
    engagements = _gained(post_kpis(earlier).engagements, post_kpis(later).engagements)
    return Growth(
        account_id=later.account_id,
        post_id=later.post_id,
        observed_from=earlier.observed_at,
        observed_to=later.observed_at,
        hours=hours,
        views_gained=views,
        engagements_gained=engagements,
        views_per_hour=None if "views" in decreased else _ratio(views, hours),
        engagements_per_hour=None if set(decreased) - {"views"} else _ratio(engagements, hours),
        decreased=decreased,
    )


def growth_series(readings: Iterable[PostInsights]) -> tuple[Growth, ...]:
    """The growth between each reading of a post and the next one. Readings can be unsorted."""
    by_time = {reading.observed_at: reading for reading in readings}
    ordered = [by_time[moment] for moment in sorted(by_time)]
    return tuple(growth(a, b) for a, b in pairwise(ordered))


class FollowerGrowth(_Kpis):
    account_id: ThreadsId
    observed_from: UtcDatetime
    observed_to: UtcDatetime
    hours: float
    followers_gained: int | None
    """Negative when you lost followers."""


def follower_growth(earlier: FollowerCount, later: FollowerCount) -> FollowerGrowth:
    """Followers gained between two readings. Threads can't say which post they came from."""
    _same_account(earlier.account_id, later.account_id)
    hours = _hours(earlier.observed_at, later.observed_at)
    if hours <= 0:
        raise InvalidInputError("The later reading must be after the earlier one.")
    return FollowerGrowth(
        account_id=later.account_id,
        observed_from=earlier.observed_at,
        observed_to=later.observed_at,
        hours=hours,
        followers_gained=_gained(earlier.followers.value, later.followers.value),
    )


class GroupChange(_Kpis):
    account_id: ThreadsId
    breakdown: str
    group_code: str
    group_name: str
    share_before: float | None
    share_now: float | None
    share_change: float | None
    """0.01 is one percentage point."""
    followers_change: int


def demographics_change(earlier: Demographics, later: Demographics) -> tuple[GroupChange, ...]:
    """How the follower groups changed, largest change in share first.

    Groups in only one of the readings are left out: Meta may simply not have listed them.
    """
    _same_account(earlier.account_id, later.account_id)
    if earlier.breakdown != later.breakdown:
        raise InvalidInputError("The readings have different breakdowns.")
    if later.observed_at <= earlier.observed_at:
        raise InvalidInputError("The later reading must be after the earlier one.")
    before = {group.code: group for group in earlier.groups}
    changes = [
        GroupChange(
            account_id=later.account_id,
            breakdown=later.breakdown,
            group_code=group.code,
            group_name=group.name,
            share_before=old.share,
            share_now=group.share,
            share_change=(
                group.share - old.share
                if group.share is not None and old.share is not None
                else None
            ),
            followers_change=group.followers - old.followers,
        )
        for group in later.groups
        if (old := before.get(group.code)) is not None
    ]
    return tuple(sorted(changes, key=lambda c: (-abs(c.share_change or 0), c.group_code)))


# Posts at the same age


class Milestone(_Model):
    """An age at which posts are compared, and how much later the reading may be."""

    label: str
    hours: float
    tolerance_hours: float


MILESTONES = (
    Milestone(label="1 h", hours=1, tolerance_hours=1 / 3),
    Milestone(label="6 h", hours=6, tolerance_hours=1 / 3),
    Milestone(label="12 h", hours=12, tolerance_hours=1 / 3),
    Milestone(label="24 h", hours=24, tolerance_hours=0.5),
    Milestone(label="48 h", hours=48, tolerance_hours=2),
    Milestone(label="7 days", hours=168, tolerance_hours=6),
)


class MilestoneStatus(StrEnum):
    MEASURED = "measured"
    MISSED = "missed"
    """No reading was taken in time. Threads has no past values, so it can't be filled in."""
    NOT_YET = "not_yet"


class MilestoneReading(_Model):
    label: str
    status: MilestoneStatus
    observed_at: UtcDatetime | None = None
    age_hours: float | None = None
    """The actual age of the post at the reading."""
    views: int | None = None
    engagements: int | None = None


class PostMilestones(_Model):
    """One post at fixed ages, and how much of its result came in the first 24 hours."""

    post_id: ThreadsId
    milestones: tuple[MilestoneReading, ...]
    latest_views: int | None
    latest_engagements: int | None
    views_after_24h: int | None
    engagements_after_24h: int | None
    first_24h_share_of_views: float | None
    """Views at 24 hours / latest views. Needs a reading at 24 hours."""
    first_24h_share_of_engagements: float | None

    def to_rows(self) -> list[Row]:
        """One row per age."""
        return [
            {"post_id": self.post_id, **entry.model_dump(), "status": entry.status.value}
            for entry in self.milestones
        ]


def post_milestones(
    post: Post,
    readings: Iterable[PostInsights],
    *,
    now: datetime | None = None,
    milestones: Sequence[Milestone] = MILESTONES,
) -> PostMilestones:
    """What a post had reached at each age, from the readings you saved.

    Each age uses the first reading at or shortly after it. Readings of other posts are ignored.
    Engagements exclude likes.
    """
    moment = now if now is not None else datetime.now(UTC)
    if moment.utcoffset() is None:
        raise InvalidInputError("now must be a datetime with a time zone.")
    mine = [reading for reading in readings if reading.post_id == post.id]
    _same_account(*(reading.account_id for reading in mine))
    history = [post_kpis(r, post=post) for r in sorted(mine, key=lambda r: r.observed_at)]
    age_now = _hours(post.published_at, moment)

    def at_age(hours: float, tolerance: float) -> PostKpis | None:
        for kpis in history:
            if kpis.age_hours is not None and hours <= kpis.age_hours <= hours + tolerance:
                return kpis
        return None

    entries = []
    for milestone in milestones:
        found = at_age(milestone.hours, milestone.tolerance_hours)
        if found is None:
            late = age_now > milestone.hours + milestone.tolerance_hours
            status = MilestoneStatus.MISSED if late else MilestoneStatus.NOT_YET
            entries.append(MilestoneReading(label=milestone.label, status=status))
            continue
        entries.append(
            MilestoneReading(
                label=milestone.label,
                status=MilestoneStatus.MEASURED,
                observed_at=found.observed_at,
                age_hours=found.age_hours,
                views=found.views,
                engagements=found.engagements,
            )
        )
    day_one, latest = at_age(24, 0.5), history[-1] if history else None
    first_views, first_engagements = (
        (day_one.views, day_one.engagements) if day_one else (None, None)
    )
    views, engagements = (latest.views, latest.engagements) if latest else (None, None)
    return PostMilestones(
        post_id=post.id,
        milestones=tuple(entries),
        latest_views=views,
        latest_engagements=engagements,
        views_after_24h=_gained(first_views, views),
        engagements_after_24h=_gained(first_engagements, engagements),
        first_24h_share_of_views=_ratio(first_views, views),
        first_24h_share_of_engagements=_ratio(first_engagements, engagements),
    )
