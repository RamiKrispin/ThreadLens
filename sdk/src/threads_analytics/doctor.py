"""`threads-analytics doctor`: finds setup problems and says how to solve them."""

from __future__ import annotations

import argparse
import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from itertools import islice
from typing import Any, NoReturn

from .auth import DEFAULT_TOKEN_VARIABLE, EnvToken, TokenProvider
from .client import ThreadsClient
from .errors import (
    AuthenticationError,
    NetworkError,
    PermissionDeniedError,
    ThreadsError,
    TokenError,
)
from .models import TokenInfo, _Model
from .transport import Clock, utc_now

WARN_BEFORE = timedelta(days=7)
SETUP_GUIDE = "https://github.com/RamiKrispin/ThreadLens/blob/main/sdk/docs/setup.md"
_NEW_TOKEN = "Create a new token in your Meta app."  # noqa: S105 - advice, not a token


class CheckStatus(StrEnum):
    OK = "ok"
    WARNING = "warning"
    """The SDK works, but something needs attention."""
    PROBLEM = "problem"
    """Part of the SDK, or all of it, does not work."""


class Check(_Model):
    """One thing that was checked. It never holds the token."""

    name: str
    status: CheckStatus
    message: str
    advice: str | None = None


def run_checks(
    tokens: TokenProvider, *, clock: Clock = utc_now, **options: Any
) -> tuple[Check, ...]:
    """Check the token, its permissions and end date, and that stats can be read.

    options: passed on to ThreadsClient.
    """
    try:
        kind_problem = _wrong_kind(tokens.get_token().get_secret_value())
    except TokenError as err:
        return (_problem("Token", str(err), "Set it to your 60-day Threads user token."),)
    if kind_problem:
        return (_problem("Token", kind_problem, "Use a Threads user token instead."),)

    with ThreadsClient(tokens, clock=clock, **options) as client:
        try:
            account = client.me()
        except ThreadsError as err:
            return (_problem("Account", str(err), _advice(err)),)
        checks = [_ok("Account", f"The token belongs to {account.username or account.id}.")]

        try:
            info = client.token_info()
        except ThreadsError as err:
            text = f"Threads did not give the token's permissions and end date: {err}"
            advice = "Add your account as a Threads tester in the Meta app."
            checks.append(_warning("Token details", text, advice))
        else:
            checks += _token_checks(info, clock())

        checks.append(
            _read(
                "Stats",
                lambda: client.follower_count().followers.value,
                "threads_manage_insights",
                _problem,
            )
        )
        checks.append(
            _read(
                "Replies",
                lambda: list(islice(client.iter_replies(page_size=1), 1)),
                "threads_read_replies",
                _warning,
            )
        )
    return tuple(checks)


def _wrong_kind(token: str) -> str | None:
    if token.upper().startswith("TH|"):
        return "This is an app token, which can't read an account."
    if re.fullmatch(r"[0-9a-f]{32}", token):
        return "This looks like an app secret, not a token."
    return None


def _token_checks(info: TokenInfo, now: datetime) -> list[Check]:
    checks = []
    if not info.is_valid:
        checks.append(_problem("Token details", "Threads says the token is not valid.", _NEW_TOKEN))
    if info.type not in (None, "USER"):
        text = f"This is a token of type {info.type}, not a user token."
        checks.append(_problem("Token details", text, _NEW_TOKEN))

    end = info.expires_at
    if end is None:
        checks.append(_warning("End date", "Threads gave no end date for the token."))
    elif info.is_short_lived:
        advice = "Exchange it for a 60-day token. The setup guide shows how."
        checks.append(
            _warning("End date", f"This is a short-lived token, until {_time(end)}.", advice)
        )
    else:
        text = f"The token works until {_time(end)}, {max(0, (end - now).days)} days from now."
        start = info.refreshable_from
        if start is not None and start > now:
            text += f" It can be refreshed from {_time(start)}."
        advice = "Refresh it with ThreadsClient.refresh_token() and save the new token."
        soon = end - now <= WARN_BEFORE
        checks.append(_warning("End date", text, advice) if soon else _ok("End date", text))

    access_end = info.data_access_expires_at
    if access_end is not None and access_end - now <= WARN_BEFORE:
        text = f"The permissions end on {_time(access_end)}."
        advice = "Refresh the token. If your profile is private, approve the app again."
        checks.append(_warning("Permissions", text, advice))
    return checks


def _read(
    name: str,
    read: Callable[[], object],
    permission: str,
    failed: Callable[[str, str, str | None], Check],
) -> Check:
    """Try a real read, which says more than the list of permissions."""
    try:
        if read() is not None:
            return _ok(name, "Can be read.")
    except PermissionDeniedError as err:
        return failed(name, str(err), f"Create a new token with the {permission} permission.")
    except ThreadsError as err:
        return failed(name, str(err), _advice(err))
    return failed(name, "Threads returned no number.", "Try again later.")


def _advice(err: ThreadsError) -> str:
    if isinstance(err, AuthenticationError):
        return f"The token has expired, was revoked or is incomplete. {_NEW_TOKEN}"
    if isinstance(err, PermissionDeniedError):
        return "Create a new token with the threads_basic permission."
    if isinstance(err, NetworkError):
        return "Check your internet connection."
    return "Try again later."


def _ok(name: str, message: str) -> Check:
    return Check(name=name, status=CheckStatus.OK, message=message)


def _warning(name: str, message: str, advice: str | None = None) -> Check:
    return Check(name=name, status=CheckStatus.WARNING, message=message, advice=advice)


def _problem(name: str, message: str, advice: str | None = None) -> Check:
    return Check(name=name, status=CheckStatus.PROBLEM, message=message, advice=advice)


def _time(when: datetime) -> str:
    return f"{when.astimezone(UTC):%Y-%m-%d %H:%M} UTC"


class _Parser(argparse.ArgumentParser):
    """Doesn't repeat a token that was typed in the wrong place."""

    def error(self, message: str) -> NoReturn:
        super().error(re.sub(r"[^\s'\"]{40,}", "[hidden]", message))


def main(arguments: Sequence[str] | None = None, **options: Any) -> int:
    """The command line. Returns 1 when there is a problem."""
    parser = _Parser(prog="threads-analytics")
    commands = parser.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser("doctor", help="find setup problems; only reads from Threads")
    doctor.add_argument(
        "--variable",
        default=DEFAULT_TOKEN_VARIABLE,
        help="environment variable that holds the token (default: %(default)s)",
    )
    chosen = parser.parse_args(arguments)

    try:
        tokens = EnvToken(chosen.variable)
    except TokenError as err:
        parser.error(str(err))
    checks = run_checks(tokens, **options)
    for check in checks:
        print(f"{check.status.value.upper():<8} {check.name}: {check.message}")
        if check.advice:
            print(f"{'':<8} -> {check.advice}")
    problems = sum(check.status is CheckStatus.PROBLEM for check in checks)
    if any(check.advice for check in checks):
        print(f"\nSetup guide: {SETUP_GUIDE}")
    print("\nReady to use." if not problems else f"\nProblems found: {problems}")
    return 1 if problems else 0
