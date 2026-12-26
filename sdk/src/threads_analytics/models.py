"""Typed results. A value Threads leaves out stays missing and never becomes zero."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictStr,
    ValidationError,
    model_validator,
)

from .errors import ResponseFormatError

REPOST = "REPOST_FACADE"
POST_METRICS = ("views", "likes", "replies", "reposts", "quotes", "shares")


def _to_utc(value: object) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)  # also reads Meta's +0000 offset
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("not a time with a time zone")
    return value.astimezone(UTC)


UtcDatetime = Annotated[AwareDatetime, BeforeValidator(_to_utc)]
"""A time in UTC. Text is accepted only with a UTC offset."""

ThreadsId = Annotated[StrictStr, Field(pattern=r"^[0-9]+$")]
"""IDs are text, because they are too long for some number types."""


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

    @property
    def is_repost(self) -> bool:
        """A repost of someone else's post. It has no stats of its own."""
        return self.media_type == REPOST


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


class PostInsights(_Model):
    """The stats of one post at the time they were read."""

    account_id: ThreadsId
    post_id: ThreadsId
    observed_at: UtcDatetime
    metrics: Mapping[str, MetricValue]

    @model_validator(mode="after")
    def _every_metric_present(self) -> Self:
        absent = [name for name in POST_METRICS if name not in self.metrics]
        if absent:
            raise ValueError(f"metrics without an entry: {', '.join(absent)}")
        return self
