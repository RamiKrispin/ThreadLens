"""Typed results. A value Threads leaves out stays missing and never becomes zero."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any, Self
from zoneinfo import ZoneInfo

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SecretStr,
    StrictBool,
    StrictStr,
    ValidationError,
    model_validator,
)

from .errors import ResponseFormatError

REPOST = "REPOST_FACADE"
POST_METRICS = ("views", "likes", "replies", "reposts", "quotes", "shares")
ACCOUNT_METRICS = ("views", "likes", "replies", "reposts", "quotes", "clicks")
BREAKDOWNS = ("country", "city", "age", "gender")

PACIFIC = ZoneInfo("America/Los_Angeles")
"""Meta's days start at midnight Pacific time."""

LIKES_WARNING = (
    "Threads returns far too few likes for single posts: about 5% of what the app showed in one "
    "check. KPIs leave likes out unless you add them."
)

Row = dict[str, Any]
"""One flat line of a table: text, numbers, times or None."""


def _to_utc(value: object) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)  # also reads Meta's +0000 offset
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("not a time with a time zone")
    return value.astimezone(UTC)


UtcDatetime = Annotated[AwareDatetime, BeforeValidator(_to_utc)]
"""A time in UTC. Text is accepted only with a UTC offset."""


def _from_unix(value: object) -> object:
    if type(value) is int and value >= 0:
        return datetime.fromtimestamp(value, UTC) if value else None  # Meta uses 0 for "never"
    if value is None or isinstance(value, datetime):
        return value
    raise ValueError("not a time in seconds")


UnixTime = Annotated[AwareDatetime | None, BeforeValidator(_from_unix)]
"""A time that Threads gives in seconds since 1970."""

ThreadsId = Annotated[StrictStr, Field(pattern=r"^[0-9]+$")]
"""IDs are text, because they are too long for some number types."""


def _linked_id(value: object) -> object:
    return value.get("id") if isinstance(value, Mapping) else value


LinkedId = Annotated[ThreadsId | None, BeforeValidator(_linked_id)]
"""The ID of another post, which Threads wraps in an object."""


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    @classmethod
    def from_api(cls, data: object) -> Self:
        """Read one record. The error names the wrong fields but never shows their values."""
        problem = ""
        try:
            return cls.model_validate(data)
        except ValidationError as err:
            fields = {str(e["loc"][0]) if e["loc"] else "record" for e in err.errors()}
            problem = ", ".join(sorted(fields))
        # Raised outside the except block, so the original error and its values are not attached.
        raise ResponseFormatError(f"{cls.__name__} has missing or unexpected values: {problem}")


class Account(_Model):
    """The account that owns the token."""

    id: ThreadsId
    username: StrictStr | None = None
    name: StrictStr | None = None
    biography: StrictStr | None = Field(default=None, alias="threads_biography")
    is_verified: StrictBool | None = None

    def to_rows(self) -> list[Row]:
        row = self.model_dump()
        return [{"account_id": row.pop("id"), **row}]


class TokenInfo(_Model):
    """What Threads says about the access token. It never holds the token itself."""

    is_valid: StrictBool
    type: StrictStr | None = None
    """`USER` for the kind of token the SDK needs."""
    application: StrictStr | None = None
    """The name of the Meta app the token belongs to."""
    user_id: ThreadsId | None = None
    scopes: tuple[StrictStr, ...] = ()
    """The permissions, such as `threads_basic`."""
    issued_at: UnixTime = None
    expires_at: UnixTime = None
    """`None` when Threads gives no end date."""
    data_access_expires_at: UnixTime = None
    """When the permissions end. Refreshing extends them for public profiles only."""

    @property
    def is_short_lived(self) -> bool:
        """A token of an hour or two. It can't be refreshed, only exchanged for a 60-day token."""
        if self.issued_at is None or self.expires_at is None:
            return False
        return self.expires_at - self.issued_at <= timedelta(days=1)

    @property
    def refreshable_from(self) -> datetime | None:
        """Threads refreshes a token once it is 24 hours old."""
        return self.issued_at + timedelta(hours=24) if self.issued_at else None


class RefreshedToken(_Model):
    """A renewed token. Read it with `token.get_secret_value()`, only to store it safely."""

    token: SecretStr
    expires_at: UtcDatetime


class Post(_Model):
    """One of your posts. `None` means Threads did not return the field."""

    id: ThreadsId
    published_at: UtcDatetime = Field(alias="timestamp")
    media_type: StrictStr | None = None
    """As Threads names it. `TEXT_POST` also covers posts with a GIF or a poll."""
    username: StrictStr | None = None
    permalink: StrictStr | None = None
    shortcode: StrictStr | None = None
    text: StrictStr | None = None
    topic_tag: StrictStr | None = None
    is_quote_post: StrictBool | None = None
    has_replies: StrictBool | None = None
    link_attachment_url: StrictStr | None = None
    root_id: LinkedId = Field(default=None, alias="root_post")
    """For your replies: the post that started the conversation."""
    replied_to_id: LinkedId = Field(default=None, alias="replied_to")
    """For your replies: the post it answers."""

    @property
    def is_repost(self) -> bool:
        """A repost of someone else's post. It has no stats of its own."""
        return self.media_type == REPOST

    def to_rows(self) -> list[Row]:
        row = self.model_dump()
        return [{"post_id": row.pop("id"), **row}]


class PostThread(_Model):
    """A post and your own replies that continue it, in reading order."""

    parts: Annotated[tuple[Post, ...], Field(min_length=1)]

    @property
    def root(self) -> Post:
        return self.parts[0]

    def to_rows(self) -> list[Row]:
        return [
            {"thread_id": self.root.id, "part": number, **row}
            for number, post in enumerate(self.parts, 1)
            for row in post.to_rows()
        ]


class InvalidRecord(_Model):
    """A post that could not be read. It holds no content from the post."""

    id: str | None
    reason: str


class PostPage(_Model):
    """One page of posts, for programs that save their progress."""

    posts: tuple[Post, ...]
    invalid: tuple[InvalidRecord, ...] = ()
    next_cursor: str | None = None
    """Pass this as `after` to continue later. `None` means the list is complete."""


class MetricStatus(StrEnum):
    OK = "ok"
    MISSING = "missing"
    """Threads left the metric out."""
    UNSUPPORTED = "unsupported"
    """Threads refused to give the metric."""
    NOT_APPLICABLE = "not_applicable"
    """The metric does not exist for this item, such as a repost."""
    INVALID = "invalid"
    """Threads returned something that is not a count."""


class MetricValue(_Model):
    """A count and its status. Only an `ok` value has a number, and zero is a real zero."""

    value: Annotated[int, Field(strict=True, ge=0)] | None = None
    status: MetricStatus

    @model_validator(mode="after")
    def _value_matches_status(self) -> Self:
        if (self.value is not None) != (self.status is MetricStatus.OK):
            raise ValueError("a metric has a value exactly when its status is ok")
        return self

    @classmethod
    def from_raw(cls, raw: Any) -> Self:
        """Read a count from a response, without turning anything else into a number."""
        if raw is None:
            return cls(status=MetricStatus.MISSING)
        if type(raw) is int and raw >= 0:  # type() because True is also an int
            return cls(value=raw, status=MetricStatus.OK)
        return cls(status=MetricStatus.INVALID)


class _Reading(_Model):
    """Something read from Threads at one moment."""

    account_id: ThreadsId
    observed_at: UtcDatetime


class _MetricReading(_Reading):
    metrics: Mapping[str, MetricValue]
    reasons: Mapping[str, str] = Field(default_factory=dict)
    """Why Threads refused a metric, by metric name."""

    def count(self, metric: str) -> int | None:
        """The number, or None when there is none. The reason is in `metrics[metric].status`."""
        found = self.metrics.get(metric)
        return found.value if found else None

    def _metric_columns(self) -> Row:
        columns: Row = {}
        for name, metric in self.metrics.items():
            columns[name] = metric.value
            columns[f"{name}_status"] = metric.status.value
        return columns


class PostInsights(_MetricReading):
    """The stats of one post at the time they were read: totals so far, not a history.

    Don't rely on `likes`. See `warnings`.
    """

    post_id: ThreadsId

    @model_validator(mode="after")
    def _every_metric_present(self) -> Self:
        absent = [name for name in POST_METRICS if name not in self.metrics]
        if absent:
            raise ValueError(f"metrics without an entry: {', '.join(absent)}")
        return self

    @property
    def warnings(self) -> tuple[str, ...]:
        """Known problems with these numbers."""
        return (LIKES_WARNING,) if self.count("likes") is not None else ()

    def to_rows(self) -> list[Row]:
        return [
            {
                "account_id": self.account_id,
                "post_id": self.post_id,
                "observed_at": self.observed_at,
                **self._metric_columns(),
                "likes_reliable": False,
            }
        ]


class PostFailure(_Model):
    """A post whose stats could not be read."""

    post_id: ThreadsId
    error: str
    """The name of the error, such as `NotFoundError`."""
    message: str
    attempted: bool = True
    """False when reading stopped before this post, because every request would have failed."""

    def to_rows(self) -> list[Row]:
        return [self.model_dump()]


class PostInsightsBatch(_Model):
    """The stats of many posts. Every post is in exactly one of the two lists."""

    insights: tuple[PostInsights, ...]
    failures: tuple[PostFailure, ...] = ()

    def to_rows(self) -> list[Row]:
        """The stats that were read. Failures have their own rows: `to_rows(batch.failures)`."""
        return [row for reading in self.insights for row in reading.to_rows()]


class DailyCount(_Model):
    """One of Meta's days."""

    end_time: UtcDatetime
    """Exactly as Meta gives it. Despite the name, the day starts then, at midnight Pacific."""
    views: MetricValue

    @property
    def pacific_date(self) -> date:
        """The day these views belong to, in Pacific time."""
        return self.end_time.astimezone(PACIFIC).date()


class LinkClicks(_Model):
    """Clicks on one link you shared, in all posts together."""

    url: str
    clicks: MetricValue


class AccountInsights(_MetricReading):
    """The stats of the whole account over a period.

    `views` is the sum of `views_by_day`. Meta calls it profile views, but it seems to include
    views of your posts. `replies` counts only replies directly to your posts.
    """

    since: UtcDatetime
    until: UtcDatetime
    views_by_day: tuple[DailyCount, ...] = ()
    """Oldest first. The day that was already under way at `since` is left out, so that two
    periods in a row never count a day twice. The last day may still be under way."""
    clicks_by_link: tuple[LinkClicks, ...] = ()
    """Most clicked first."""

    def _period_columns(self) -> Row:
        return {
            "account_id": self.account_id,
            "observed_at": self.observed_at,
            "since": self.since,
            "until": self.until,
        }

    def to_rows(self) -> list[Row]:
        """One row with the totals."""
        return [{**self._period_columns(), **self._metric_columns()}]

    def daily_rows(self) -> list[Row]:
        """One row per day."""
        return [
            {
                "account_id": self.account_id,
                "observed_at": self.observed_at,
                "end_time": day.end_time,
                "pacific_date": day.pacific_date,
                "views": day.views.value,
                "views_status": day.views.status.value,
            }
            for day in self.views_by_day
        ]

    def link_rows(self) -> list[Row]:
        """One row per link."""
        return [
            {
                **self._period_columns(),
                "url": link.url,
                "clicks": link.clicks.value,
                "clicks_status": link.clicks.status.value,
            }
            for link in self.clicks_by_link
        ]


class FollowerCount(_Reading):
    """Your followers at the time of reading. Threads has no earlier counts."""

    followers: MetricValue

    def to_rows(self) -> list[Row]:
        return [
            {
                "account_id": self.account_id,
                "observed_at": self.observed_at,
                "followers": self.followers.value,
                "followers_status": self.followers.status.value,
            }
        ]


class FollowerGroup(_Model):
    """Followers in one country, city, age range or gender."""

    code: str
    """As Meta names it, such as `US` or `25-34`."""
    name: str
    followers: Annotated[int, Field(strict=True, ge=0)]
    share: float | None
    """Fraction of all followers, not only of those Meta placed in a group."""


class Demographics(_Reading):
    """Your followers by country, city, age or gender. Meta can't combine these."""

    breakdown: str
    status: MetricStatus
    groups: tuple[FollowerGroup, ...]
    """Largest first, and ages from young to old."""
    followers: MetricValue
    """All followers."""

    @property
    def covered(self) -> int | None:
        """Followers that Meta placed in a group. It lists only the largest cities, for example."""
        return sum(group.followers for group in self.groups) if self.groups else None

    @property
    def covered_share(self) -> float | None:
        """Can be slightly above 1, because Meta counts the groups and the total separately."""
        total = self.followers.value
        return self.covered / total if self.covered is not None and total else None

    @property
    def largest(self) -> FollowerGroup | None:
        return max(self.groups, key=lambda group: group.followers, default=None)

    def to_rows(self) -> list[Row]:
        """One row per group."""
        return [
            {
                "account_id": self.account_id,
                "observed_at": self.observed_at,
                "breakdown": self.breakdown,
                "group_code": group.code,
                "group_name": group.name,
                "followers": group.followers,
                "share": group.share,
            }
            for group in self.groups
        ]
