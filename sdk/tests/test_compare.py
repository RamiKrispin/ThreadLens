"""The comparison with the notebooks, on the simulated API: it passes, and it notices errors."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from compare_with_notebooks import Comparison, Fetch, NotebookError, Rounded, matches
from fake_api import NOW, TOKEN, FakeThreads, make_post, make_reply


@pytest.fixture
def api() -> FakeThreads:
    api = FakeThreads([make_post(n) for n in range(1, 31) if n not in (4, 5)])
    api.replies = [make_reply(4, 5, 6), make_reply(5, 6, 6)]
    return api


def fetch_from(api: FakeThreads) -> Fetch:
    def fetch(path: str, **params: Any) -> dict[str, Any]:
        with httpx.Client(transport=api.transport) as http:
            url = f"https://graph.threads.com/v1.0/{path}"
            response = http.get(url, params={"access_token": TOKEN, **params})
        if not response.is_success:
            raise NotebookError(f"HTTP {response.status_code}")
        body: dict[str, Any] = response.json()
        return body

    return fetch


def test_equal(api: FakeThreads, capsys: pytest.CaptureFixture[str]) -> None:
    with api.client() as client:
        assert Comparison(client, fetch_from(api), NOW).run()
    shown = capsys.readouterr().out
    assert "FAIL" not in shown
    assert "SKIP" not in shown
    assert "3 parts" in shown
    assert TOKEN not in shown
    assert "Example post" not in shown


def test_wrong_number_is_noticed(api: FakeThreads, capsys: pytest.CaptureFixture[str]) -> None:
    fetch = fetch_from(api)

    def off_by_one(path: str, **params: Any) -> dict[str, Any]:
        body = fetch(path, **params)
        for item in body.get("data", []):
            if item.get("name") == "replies" and "total_value" in item:
                item["total_value"]["value"] += 1
        return body

    with api.client() as client:
        assert not Comparison(client, off_by_one, NOW).run()
    shown = capsys.readouterr().out
    assert "FAIL  totals, changes and rates" in shown
    assert "FAIL  weekly totals" in shown
    assert "PASS  country" in shown


def test_failed_part_does_not_hide_the_others(
    api: FakeThreads, capsys: pytest.CaptureFixture[str]
) -> None:
    fetch = fetch_from(api)

    def fails(path: str, **params: Any) -> dict[str, Any]:
        if "breakdown" in params:
            raise NotebookError("HTTP 500")
        return fetch(path, **params)

    with api.client() as client:
        assert not Comparison(client, fails, NOW).run()
    shown = capsys.readouterr().out
    assert "FAIL  could not be compared: NotebookError: HTTP 500" in shown
    assert "PASS  parts and totals" in shown


@pytest.mark.parametrize(
    ("notebook", "sdk", "equal"),
    [
        (Rounded(0.16, 2), 0.1552, True),
        (Rounded(0.16, 2), 0.1549, False),
        (Rounded(None, 2), None, True),
        (Rounded(None, 2), 0.0, False),
        (Rounded(0.0, 2), None, False),
        (5, 5, True),
        (0, None, False),
    ],
)
def test_matches(notebook: Any, sdk: Any, equal: bool) -> None:
    assert matches(notebook, sdk) is equal
