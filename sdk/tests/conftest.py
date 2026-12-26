from __future__ import annotations

import socket
from typing import Any

import pytest
from fake_api import FakeThreads


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests can't use the real token or reach anything outside this computer."""
    monkeypatch.delenv("THREADS_API_KEY", raising=False)
    real = socket.socket.connect

    def connect(self: socket.socket, address: Any) -> None:
        if not isinstance(address, tuple) or address[0] != "127.0.0.1":
            raise AssertionError("A test tried to use the network")
        real(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)


@pytest.fixture
def api() -> FakeThreads:
    return FakeThreads()
