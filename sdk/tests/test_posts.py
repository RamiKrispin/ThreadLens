"""The account, lists of posts and single posts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import httpx
import pytest
from fake_api import NOW, FakeThreads, error, make_post

from threads_analytics import (
    InvalidInputError,
    InvalidRecordWarning,
    InvalidRequestError,
    NetworkError,
    NotFoundError,
    PaginationError,
    ResponseFormatError,
)

NEXT = "https://graph.threads.com/v1.0/100/threads?access_token=x&after="


def ids(posts: Any) -> list[int]:
    return [int(post.id) - 18000000000000000 for post in posts]


def page(*numbers: int, after: str | None = None, link: str | None = None) -> dict[str, Any]:
    paging: dict[str, Any] = {}
    if after:
        paging["cursors"] = {"after": after}
    if link:
        paging["next"] = link
    return {"data": [make_post(n) for n in numbers], "paging": paging}


def test_account(api: FakeThreads) -> None:
    with api.client() as client:
        account = client.me()
    assert (account.id, account.username, account.biography) == (
        "100",
        "example_author",
        "Made up",
    )


def test_all_pages_in_order(api: FakeThreads) -> None:
    with api.client() as client:
        assert ids(client.iter_posts(page_size=3)) == [1, 2, 3, 4, 5, 6, 7]
    assert api.sent("after") == [None, "cursor-3", "cursor-6"]
    assert api.sent("limit") == ["3"] * 3


def test_pages_are_read_only_when_needed(api: FakeThreads) -> None:
    with api.client() as client:
        posts = client.iter_posts(page_size=2)
        assert api.requests == []
        next(posts)
        next(posts)
        assert len(api.requests) == 1
        next(posts)
        assert len(api.requests) == 2


def test_post_on_two_pages_is_returned_once(api: FakeThreads) -> None:
    api.pages = {None: page(1, 2, 2, after="a"), "a": page(2, 3)}
    with api.client() as client:
        assert ids(client.iter_posts()) == [1, 2, 3]


def test_same_time_does_not_mean_same_post(api: FakeThreads) -> None:
    api.posts = [make_post(1), make_post(2, timestamp=make_post(1)["timestamp"])]
    with api.client() as client:
        assert ids(client.iter_posts(page_size=1)) == [1, 2]


def test_empty_account(api: FakeThreads) -> None:
    api.posts = []
    with api.client() as client:
        assert list(client.iter_posts()) == []


def test_empty_last_page(api: FakeThreads) -> None:
    api.pages = {None: page(1, after="a"), "a": page(after="a")}
    with api.client() as client:
        pages = list(client.iter_post_pages())
    assert [ids(p.posts) for p in pages] == [[1], []]
    assert pages[-1].next_cursor is None


def test_empty_page_in_the_middle(api: FakeThreads) -> None:
    api.pages = {
        None: page(1, after="a"),
        "a": page(after="b", link=NEXT + "b"),
        "b": page(2),
    }
    with api.client() as client:
        assert ids(client.iter_posts()) == [1, 2]


def test_cursor_that_is_only_in_the_link(api: FakeThreads) -> None:
    """The link points to another host. Only its cursor may be used."""
    api.pages = {None: page(1, link="https://evil.test/steal?after=a"), "a": page(2)}
    with api.client() as client:
        assert ids(client.iter_posts()) == [1, 2]
    assert {request.url.host for request in api.requests} == {"graph.threads.com"}


def test_link_without_cursor(api: FakeThreads) -> None:
    api.pages = {None: page(1, link="https://graph.threads.com/v1.0/100/threads")}
    with api.client() as client, pytest.raises(PaginationError):
        list(client.iter_posts())


def test_repeated_cursor_is_an_error_not_an_end(api: FakeThreads) -> None:
    api.pages = {None: page(1, after="a"), "a": page(2, after="a")}
    found = []
    with api.client() as client, pytest.raises(PaginationError):
        for post in client.iter_posts():
            found.append(post)
    assert ids(found) == [1, 2]
    assert len(api.requests) == 2


def test_failure_on_a_later_page_is_an_error(api: FakeThreads) -> None:
    with api.client(max_retries=0) as client:
        posts = client.iter_posts(page_size=1)
        next(posts)
        api.queue = [httpx.ConnectError("x")]
        with pytest.raises(NetworkError):
            next(posts)


def test_rejected_cursor(api: FakeThreads) -> None:
    api.queue = [error(400, 100, "Invalid cursor")]
    with api.client() as client, pytest.raises(InvalidRequestError):
        list(client.iter_post_pages(after="old"))


def test_resume_from_a_cursor(api: FakeThreads) -> None:
    with api.client() as client:
        first = next(client.iter_post_pages(page_size=3))
        rest = client.iter_post_pages(page_size=3, after=first.next_cursor)
        assert [ids(p.posts) for p in rest] == [[4, 5, 6], [7]]


def test_bad_record_does_not_hide_the_others(api: FakeThreads) -> None:
    api.posts = [
        make_post(1),
        make_post(2, timestamp=None, text="private words"),
        "?",
        make_post(3),
    ]
    with api.client() as client:
        with pytest.warns(InvalidRecordWarning) as caught:
            assert ids(client.iter_posts()) == [1, 3]
        (only,) = client.iter_post_pages()
    assert len(caught) == 2
    assert "private words" not in str([w.message for w in caught])
    assert caught[0].filename == __file__
    assert [record.id for record in only.invalid] == [make_post(2)["id"], None]


def test_list_without_data(api: FakeThreads) -> None:
    api.pages = {None: {"paging": {}}}
    with api.client() as client, pytest.raises(ResponseFormatError):
        list(client.iter_posts())


def test_date_range(api: FakeThreads) -> None:
    with api.client() as client:
        posts = client.iter_posts(
            since=NOW - timedelta(hours=5), until=NOW - timedelta(hours=2), page_size=2
        )
        assert ids(posts) == [2, 3, 4, 5]
    assert api.sent("since") == [str(int(NOW.timestamp()) - 5 * 3600)] * 2


def test_date_range_in_another_time_zone(api: FakeThreads) -> None:
    local = datetime(2026, 12, 25, 6, tzinfo=timezone(timedelta(hours=-8)))
    with api.client() as client:
        list(client.iter_posts(since=local))
    assert api.sent("since") == [str(int(datetime(2026, 12, 25, 14, tzinfo=UTC).timestamp()))]


@pytest.mark.parametrize(
    "bad",
    [
        {"since": datetime(2026, 12, 1)},
        {"until": "2026-12-01"},
        {"since": NOW, "until": NOW - timedelta(days=1)},
        {"since": NOW, "until": NOW},
        {"since": datetime(2023, 1, 1, tzinfo=UTC)},
        {"until": NOW + timedelta(days=1)},
        {"page_size": 0},
        {"page_size": 101},
        {"page_size": True},
    ],
)
def test_bad_arguments_fail_at_once(api: FakeThreads, bad: dict[str, Any]) -> None:
    with api.client() as client, pytest.raises(InvalidInputError):
        client.iter_posts(**bad)
    assert api.requests == []


def test_one_post(api: FakeThreads) -> None:
    with api.client() as client:
        assert client.get_post("18000000000000003").text == "Example post 3"


def test_unknown_post(api: FakeThreads) -> None:
    with api.client() as client, pytest.raises(NotFoundError):
        client.get_post("999")


@pytest.mark.parametrize("bad", ["", "me/threads", "../1", "1?x=2", "1\n", 18000000000000003])
def test_bad_post_id(api: FakeThreads, bad: Any) -> None:
    with api.client() as client, pytest.raises(InvalidInputError):
        client.get_post(bad)
    assert api.requests == []
