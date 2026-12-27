"""Token details, refresh, and the doctor command."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from fake_api import NEW_TOKEN, NOW, TOKEN, FakeThreads, error

from threads_analytics import (
    AuthenticationError,
    Check,
    ResponseFormatError,
    StaticToken,
    ThreadsError,
    run_checks,
)
from threads_analytics.doctor import main

DAY = timedelta(days=1)


def options(api: FakeThreads) -> dict[str, Any]:
    return {"http_transport": api.transport, "clock": lambda: api.now, "sleep": api.waits.append}


def checked(api: FakeThreads, token: str = TOKEN) -> dict[str, Check]:
    return {check.name: check for check in run_checks(StaticToken(token), **options(api))}


def assert_clean(text: str) -> None:
    for token in (TOKEN, NEW_TOKEN):
        assert token not in text
        assert quote(token, safe="") not in text


def seconds(when: Any) -> int:
    return int(when.timestamp())


def test_token_info(api: FakeThreads, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with api.client() as client:
        info = client.token_info()
    assert (info.is_valid, info.type, info.user_id) == (True, "USER", "100")
    assert info.expires_at == NOW + 50 * DAY
    assert info.refreshable_from == NOW - 9 * DAY
    assert "threads_manage_insights" in info.scopes
    assert not info.is_short_lived
    assert "debug_token" in caplog.text
    assert_clean(caplog.text + repr(info))


def test_zero_means_no_end_date(api: FakeThreads) -> None:
    assert api.token_info is not None
    api.token_info["expires_at"] = 0
    with api.client() as client:
        assert client.token_info().expires_at is None
    assert checked(api)["End date"].status == "warning"


@pytest.mark.parametrize("bad", [True, -1, "soon", 1.5])
def test_malformed_date_is_refused(api: FakeThreads, bad: object) -> None:
    assert api.token_info is not None
    api.token_info["expires_at"] = bad
    with api.client() as client, pytest.raises(ResponseFormatError, match="expires_at"):
        client.token_info()


def test_refresh(api: FakeThreads, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with api.client() as client:
        renewed = client.refresh_token()
        client.me()
    assert renewed.token.get_secret_value() == NEW_TOKEN
    assert renewed.expires_at == NOW + 60 * DAY
    assert api.requests[0].url.path == "/refresh_access_token"  # without a version
    assert api.sent("access_token") == [TOKEN, TOKEN]  # the client keeps its own token
    assert_clean(caplog.text + repr(renewed) + str(renewed) + renewed.model_dump_json())


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"access_token": NEW_TOKEN},
        {"access_token": NEW_TOKEN, "expires_in": 0},
        {"access_token": NEW_TOKEN, "expires_in": True},
        {"access_token": "", "expires_in": 100},
        {"access_token": None, "expires_in": 100},
        {"access_token": f"{NEW_TOKEN} x", "expires_in": 100},
    ],
)
def test_malformed_refresh_is_refused(api: FakeThreads, body: dict[str, Any]) -> None:
    api.queue = [httpx.Response(200, json=body)]
    with api.client() as client, pytest.raises(ResponseFormatError) as caught:
        client.refresh_token()
    assert_clean(str(caught.value))


def test_refused_refresh(api: FakeThreads) -> None:
    api.queue = [error(400, 190, f"Cannot refresh {TOKEN}")]
    with api.client() as client, pytest.raises(AuthenticationError) as caught:
        client.refresh_token()
    assert_clean(str(caught.value))


def test_everything_fine(api: FakeThreads) -> None:
    checks = checked(api)
    assert list(checks) == ["Account", "End date", "Stats", "Replies"]
    assert {check.status for check in checks.values()} == {"ok"}
    assert "50 days" in checks["End date"].message


@pytest.mark.parametrize(
    ("token", "words"),
    [("TH|123|secret", "app token"), ("0123456789abcdef" * 2, "app secret")],
)
def test_wrong_kind_of_key(api: FakeThreads, token: str, words: str) -> None:
    checks = checked(api, token)
    assert words in checks["Token"].message
    assert token not in repr(checks)
    assert not api.requests  # it was not sent anywhere


@pytest.mark.parametrize(
    ("changes", "name", "status", "words"),
    [
        ({"expires_at": seconds(NOW + 3 * DAY)}, "End date", "warning", "3 days"),
        ({"issued_at": seconds(NOW - DAY / 2)}, "End date", "ok", "refreshed from"),
        (
            {"issued_at": seconds(NOW), "expires_at": seconds(NOW + DAY / 24)},
            "End date",
            "warning",
            "short-lived",
        ),
        ({"data_access_expires_at": seconds(NOW + DAY)}, "Permissions", "warning", "end on"),
        ({"is_valid": False}, "Token details", "problem", "not valid"),
        ({"type": "APP"}, "Token details", "problem", "type APP"),
    ],
)
def test_token_problems(
    api: FakeThreads, changes: dict[str, Any], name: str, status: str, words: str
) -> None:
    assert api.token_info is not None
    api.token_info.update(changes)
    check = checked(api)[name]
    assert check.status == status
    assert words in check.message


def test_token_details_refused(api: FakeThreads) -> None:
    api.token_info = None
    checks = checked(api)
    assert checks["Token details"].status == "warning"
    assert checks["Stats"].status == "ok"


@pytest.mark.parametrize(
    ("reply", "words"),
    [
        (error(400, 190, "Session has expired"), "expired"),
        (error(400, 10, "Permission needed"), "threads_basic"),
        (httpx.ConnectError("offline"), "internet"),
        (error(400, 100, "Strange"), "later"),
    ],
)
def test_account_can_not_be_read(
    api: FakeThreads, reply: httpx.Response | Exception, words: str
) -> None:
    api.queue = [reply] * 4
    (check,) = run_checks(StaticToken(TOKEN), **options(api))
    assert check.status == "problem"
    assert words in (check.advice or "")


def test_missing_permissions(api: FakeThreads) -> None:
    original = api.handle

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(("threads_insights", "me/replies")):
            return error(400, 10, "Permission needed")
        return original(request)

    api.transport = httpx.MockTransport(handle)
    checks = checked(api)
    assert checks["Stats"].status == "problem"
    assert "threads_manage_insights" in (checks["Stats"].advice or "")
    assert checks["Replies"].status == "warning"


def test_missing_follower_count(api: FakeThreads) -> None:
    api.followers = None
    assert checked(api)["Stats"].status == "problem"


def test_command(
    api: FakeThreads, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["doctor"], **options(api)) == 1
    assert "THREADS_API_KEY is not set" in capsys.readouterr().out
    monkeypatch.setenv("OTHER", TOKEN)
    assert main(["doctor", "--variable", "OTHER"], **options(api)) == 0
    shown = capsys.readouterr().out
    assert "Ready to use." in shown
    assert_clean(shown)


@pytest.mark.parametrize("place", [["doctor", "--variable"], ["doctor"], []])
def test_token_in_the_wrong_place_is_not_repeated(
    capsys: pytest.CaptureFixture[str], place: list[str]
) -> None:
    token = "THAA" + "x1Y2" * 40
    with pytest.raises(SystemExit):
        main([*place, token])
    shown = capsys.readouterr()
    assert shown.err
    assert token not in shown.out + shown.err


def test_errors_are_sdk_errors(api: FakeThreads) -> None:
    api.token_info = None
    with api.client() as client, pytest.raises(ThreadsError):
        client.token_info()
