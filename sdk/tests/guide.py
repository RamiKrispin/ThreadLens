"""Runs the Python examples of the README and the guides against the simulated API."""

from __future__ import annotations

import getpass
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
from fake_api import NEW_TOKEN, TOKEN, FakeThreads, make_post

SDK = Path(__file__).parents[1]
README, SETUP = SDK / "README.md", SDK / "docs" / "setup.md"
REFERENCE = SDK / "docs" / "reference.md"
APP_SECRET = "made-up-app-secret"


def examples(document: Path) -> list[str]:
    return re.findall(r"^```python\n(.*?)^```", document.read_text(), re.DOTALL | re.MULTILINE)


def recent_account() -> FakeThreads:
    """The examples use the real time, so the made-up posts have to be recent too."""
    now = datetime.now(UTC)
    posts = [
        make_post(n, timestamp=f"{now - timedelta(days=n):%Y-%m-%dT%H:%M:%S}+0000")
        for n in range(1, 8)
    ]
    api = FakeThreads(posts)
    api.now = now + timedelta(minutes=1)
    return api


def exchange(url: str, params: dict[str, str]) -> httpx.Response:
    """Meta's token exchange, as its documentation describes it."""
    assert url == "https://graph.threads.com/access_token"
    assert params["grant_type"] == "th_exchange_token"
    if params["client_secret"] != APP_SECRET:
        message = f"Wrong secret for {params['access_token']}"
        return httpx.Response(400, json={"error": {"message": message}})
    body = {"access_token": NEW_TOKEN, "token_type": "bearer", "expires_in": 5183944}
    return httpx.Response(200, json=body)


def run_examples(document: Path, home: Path, secret: str = APP_SECRET) -> None:
    """Run every example in order. Later ones can use what earlier ones defined."""
    names: dict[str, Any] = {"__name__": "__main__"}
    with (
        patch.dict(os.environ, {"THREADS_API_KEY": TOKEN, "HOME": str(home)}),
        patch.object(httpx, "HTTPTransport", lambda: recent_account().transport),
        patch.object(httpx, "get", exchange),
        patch.object(getpass, "getpass", lambda prompt: secret),
    ):
        for code in examples(document):
            exec(compile(code, str(document), "exec"), names)  # noqa: S102 - our own examples
