from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fake_api import make_post
from pydantic import ValidationError

from threads_analytics import MetricStatus, MetricValue, Post, PostInsights, ResponseFormatError
from threads_analytics.models import POST_METRICS


def test_time_with_another_offset_becomes_utc() -> None:
    post = Post.from_api(make_post(1, timestamp="2026-12-25T09:30:00-0800"))
    assert post.published_at == datetime(2026, 12, 25, 17, 30, tzinfo=UTC)
    assert post.published_at.tzinfo is UTC


def test_long_id_is_kept_exactly() -> None:
    assert Post.from_api(make_post(1, id="9223372036854775809")).id == "9223372036854775809"


def test_missing_fields_stay_missing() -> None:
    post = Post.from_api({"id": "1", "timestamp": "2026-12-25T17:00:00+0000"})
    assert post.text is None
    assert post.permalink is None
    assert post.media_type is None
    assert post.has_replies is None


def test_unknown_media_type_is_kept() -> None:
    assert Post.from_api(make_post(1, media_type="HOLOGRAM")).media_type == "HOLOGRAM"


def test_repost_is_recognized() -> None:
    assert Post.from_api(make_post(1, media_type="REPOST_FACADE")).is_repost
    assert not Post.from_api(make_post(1)).is_repost


@pytest.mark.parametrize(
    "bad",
    [
        {"id": 123},
        {"id": 1.8e16},
        {"id": None},
        {"id": "../me"},
        {"timestamp": None},
        {"timestamp": "2026-12-25T17:00:00"},
        {"timestamp": "yesterday"},
        {"timestamp": 1766682000},
    ],
)
def test_bad_id_or_time_is_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ResponseFormatError):
        Post.from_api(make_post(1, **bad))


def test_error_does_not_show_the_post() -> None:
    with pytest.raises(ResponseFormatError) as caught:
        Post.from_api(make_post(1, timestamp="secret-time", text="secret words"))
    assert "timestamp" in str(caught.value)
    assert "secret" not in repr(caught.value)
    assert caught.value.__context__ is None


@pytest.mark.parametrize(
    ("raw", "value", "status"),
    [
        (0, 0, "ok"),
        (7, 7, "ok"),
        (None, None, "missing"),
        (-1, None, "invalid"),
        (True, None, "invalid"),
        (1.0, None, "invalid"),
        ("4", None, "invalid"),
        ([1], None, "invalid"),
    ],
)
def test_metric_values(raw: Any, value: int | None, status: str) -> None:
    metric = MetricValue.from_raw(raw)
    assert (metric.value, metric.status) == (value, status)


def test_metric_value_and_status_must_agree() -> None:
    with pytest.raises(ValidationError):
        MetricValue(value=0, status=MetricStatus.MISSING)
    with pytest.raises(ValidationError):
        MetricValue(status=MetricStatus.OK)


def test_post_insights_need_an_entry_for_every_metric() -> None:
    now = datetime(2026, 12, 25, tzinfo=UTC)
    metrics = {name: MetricValue.from_raw(None) for name in POST_METRICS}
    stats = PostInsights(account_id="100", post_id="1", observed_at=now, metrics=metrics)
    assert stats.metrics["likes"].status is MetricStatus.MISSING
    del metrics["likes"]
    with pytest.raises(ValidationError, match="likes"):
        PostInsights(account_id="100", post_id="1", observed_at=now, metrics=metrics)
