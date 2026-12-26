"""Reads the different shapes in which Threads returns stats."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from pydantic import SecretStr

from .auth import redact
from .errors import ResponseFormatError
from .models import DailyCount, FollowerGroup, LinkClicks, MetricStatus, MetricValue
from .names import COUNTRIES, GENDERS

Item = Mapping[str, Any]
"""One metric as Threads returns it."""

_MISSING = MetricValue(status=MetricStatus.MISSING)
_INVALID = MetricValue(status=MetricStatus.INVALID)


def metric_items(body: Mapping[str, Any]) -> dict[str, Item]:
    """The metrics in a response, by name."""
    data = body.get("data")
    if not isinstance(data, list):
        raise ResponseFormatError("The stats have no data.")
    items: dict[str, Item] = {}
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ResponseFormatError("The stats contain an entry without a metric name.")
        if item["name"] in items:
            raise ResponseFormatError("The stats contain the same metric twice.")
        items[item["name"]] = item
    return items


def single_count(item: Item | None) -> MetricValue:
    """A metric with one number, in either of the two forms Threads uses."""
    if item is None:
        return _MISSING
    if "total_value" in item:
        return _value(item["total_value"])
    values = item.get("values")
    if values is None or values == []:
        return _MISSING
    # Several values would be a series, and picking one of them would be a guess.
    return _value(values[0]) if isinstance(values, list) and len(values) == 1 else _INVALID


def _value(entry: object) -> MetricValue:
    return MetricValue.from_raw(entry.get("value")) if isinstance(entry, dict) else _INVALID


def _sum(counts: Iterable[MetricValue]) -> MetricValue:
    """A total, only when every part of it is known."""
    total = 0
    for count in counts:
        if count.value is None:
            return count
        total += count.value
    return MetricValue.from_raw(total)


def views_by_day(
    item: Item, since: datetime, until: datetime
) -> tuple[MetricValue, tuple[DailyCount, ...]]:
    """The total and the days that belong to the period."""
    if "values" not in item:
        return single_count(item), ()
    if not isinstance(item["values"], list):
        return _INVALID, ()
    days: dict[datetime, DailyCount] = {}
    unreadable = False
    for entry in item["values"]:
        try:
            end_time = entry["end_time"]
            day = DailyCount.from_api({"end_time": end_time, "views": _value(entry)})
        except (KeyError, TypeError, ResponseFormatError):
            unreadable = True
            continue
        if since <= day.end_time < until:
            # The same day with two different numbers can't be trusted.
            unreadable |= days.setdefault(day.end_time, day) != day
    ordered = tuple(days[end_time] for end_time in sorted(days))
    if unreadable:
        return _INVALID, ordered
    return (_sum(day.views for day in ordered) if ordered else _MISSING), ordered


def clicks_by_link(item: Item, token: SecretStr) -> tuple[MetricValue, tuple[LinkClicks, ...]]:
    """The total and the clicks per link. An empty list of links means no clicks."""
    if "link_total_values" not in item:
        return single_count(item), ()
    entries = item["link_total_values"]
    if not isinstance(entries, list):
        return _INVALID, ()
    found: dict[str, list[MetricValue]] = {}
    unreadable = False
    for entry in entries:
        url = entry.get("link_url") if isinstance(entry, dict) else None
        if not isinstance(url, str):
            unreadable = True
            continue
        found.setdefault(redact(url, token), []).append(_value(entry))
    links = [LinkClicks(url=url, clicks=_sum(counts)) for url, counts in found.items()]
    links.sort(key=lambda link: (-(link.clicks.value or 0), link.url))
    total = _INVALID if unreadable else _sum(link.clicks for link in links)
    return total, tuple(links)


def read_groups(
    item: Item | None, breakdown: str, followers: int | None
) -> tuple[FollowerGroup, ...]:
    """The follower groups of one breakdown."""
    if item is None:
        return ()
    counts: dict[str, int] = {}
    readable = True
    try:
        for part in item["total_value"].get("breakdowns", []):
            for result in part.get("results", []):
                code = ", ".join(result["dimension_values"])
                value = MetricValue.from_raw(result["value"]).value
                if value is None or code in counts:
                    raise ValueError
                counts[code] = value
    except (AttributeError, KeyError, TypeError, ValueError):
        readable = False
    if not readable:
        raise ResponseFormatError(f"The followers by {breakdown} have an unexpected form.")

    # Meta counts the groups and the total separately, and the groups can add up to more.
    everyone = max(followers or 0, sum(counts.values()))
    names = {"country": COUNTRIES, "gender": GENDERS}.get(breakdown, {})
    groups = [
        FollowerGroup(
            code=code,
            name=names.get(code, code),
            followers=count,
            share=count / everyone if everyone else None,
        )
        for code, count in counts.items()
    ]
    by_age = breakdown == "age"
    return tuple(sorted(groups, key=lambda g: (0 if by_age else -g.followers, g.code)))
