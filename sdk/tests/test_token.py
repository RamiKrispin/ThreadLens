"""The token must not appear in any text the SDK or its libraries produce."""

from __future__ import annotations

import logging
import threading
import traceback
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import quote

import httpx
import pytest
from fake_api import TOKEN, FakeThreads, error
from pydantic import SecretStr

from threads_analytics import (
    EnvToken,
    InvalidInputError,
    StaticToken,
    ThreadsClient,
    ThreadsError,
    TokenError,
)

FORMS = (TOKEN, quote(TOKEN, safe=""))


def assert_clean(text: str) -> None:
    assert not any(form in text for form in FORMS)


def everything_about(err: BaseException) -> str:
    """The traceback with the local variables of every frame, as error trackers record it."""
    details = traceback.TracebackException.from_exception(err, capture_locals=True)
    chained = [repr(err.__cause__), repr(err.__context__)]
    return "".join(details.format()) + repr(vars(err)) + "".join(chained)


def test_token_from_environment(api: FakeThreads, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("THREADS_API_KEY", f"  {TOKEN}\n")
    with ThreadsClient.from_env(http_transport=api.transport) as client:
        assert client.me().username == "example_author"


def test_another_variable(api: FakeThreads, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SECOND_ACCOUNT", TOKEN)
    with ThreadsClient.from_env("SECOND_ACCOUNT", http_transport=api.transport) as client:
        assert client.me().id == "100"


def test_renewed_token_is_picked_up(api: FakeThreads) -> None:
    class Rotating:
        token = "old"

        def get_token(self) -> SecretStr:
            return SecretStr(self.token)

    tokens = Rotating()
    with ThreadsClient(tokens, http_transport=api.transport) as client:
        with pytest.raises(ThreadsError):
            client.me()
        tokens.token = TOKEN
        assert client.me().id == "100"


def test_missing_token_names_the_variable() -> None:
    with pytest.raises(TokenError, match="THREADS_API_KEY is not set"):
        ThreadsClient.from_env()


def test_token_given_as_the_variable_name_is_not_repeated() -> None:
    token = "THAA" + "x1Y2" * 40
    with pytest.raises(TokenError, match="THREADS_API_KEY") as caught:
        ThreadsClient.from_env(token)
    assert token not in str(caught.value)


@pytest.mark.parametrize("bad", ["", "  ", "two words", "line\nbreak", "caf\u00e9"])
def test_malformed_token_is_refused_without_showing_it(bad: str) -> None:
    with pytest.raises(TokenError) as caught:
        StaticToken(bad)
    assert not bad.strip() or bad not in str(caught.value)


def test_wrong_token_type() -> None:
    with pytest.raises(InvalidInputError):
        ThreadsClient(None)  # type: ignore[arg-type]


def test_token_is_hidden_in_objects(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("THREADS_API_KEY", TOKEN)
    provider, client = StaticToken(TOKEN), ThreadsClient(TOKEN)
    assert_clean(repr(vars(provider)) + repr(vars(client)))
    for thing in (provider, client, provider.get_token(), EnvToken().get_token()):
        assert_clean(repr(thing) + str(thing))
    client.close()


def test_token_is_sent_but_not_logged(api: FakeThreads, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with api.client() as client:
        list(client.iter_posts(page_size=2))
    assert api.sent("access_token") == [TOKEN] * 4
    assert "graph.threads.com" in caplog.text  # httpx did log the requests
    assert_clean(caplog.text)


@pytest.mark.parametrize(
    "reply",
    [
        error(400, 190, f"Bad token {TOKEN}"),
        error(400, 100, f"See https://x.test/?access_token={quote(TOKEN, safe='')}&a=1"),
        error(400, 100, "See https://x.test/?access_token=someone-elses"),
        httpx.Response(302, headers={"Location": f"https://evil.test/?access_token={TOKEN}"}),
        httpx.Response(200, text=f"not json {TOKEN}"),
        httpx.ConnectError(f"failed for {TOKEN}"),
        httpx.ReadTimeout(f"failed for {TOKEN}"),
        httpx.DecodingError(f"failed for {TOKEN}"),
    ],
)
def test_token_is_not_in_errors(api: FakeThreads, reply: httpx.Response | Exception) -> None:
    api.queue = [reply]
    with api.client(max_retries=0) as client, pytest.raises(ThreadsError) as caught:
        client.me()
    assert_clean(str(caught.value))
    assert "someone-elses" not in str(caught.value)
    assert caught.value.__context__ is None
    # Keep only the SDK's frames: this test's own variables do hold the token.
    err = caught.value
    while err.__traceback__ and "threads_analytics" not in (
        err.__traceback__.tb_frame.f_code.co_filename
    ):
        err.__traceback__ = err.__traceback__.tb_next
    assert_clean(everything_about(err))


def test_redirect_is_not_followed(api: FakeThreads) -> None:
    api.queue = [httpx.Response(302, headers={"Location": "https://evil.test/"})]
    with api.client() as client, pytest.raises(ThreadsError):
        client.me()
    assert len(api.requests) == 1


def test_token_is_not_in_pages(api: FakeThreads) -> None:
    with api.client() as client:
        for page in client.iter_post_pages(page_size=2):
            assert_clean(repr(page) + page.model_dump_json())


class _Handler(BaseHTTPRequestHandler):
    paths: list[str]

    def do_GET(self) -> None:
        self.paths.append(self.path)
        self.send_response(200)
        self.send_header("Content-Length", "12")
        self.end_headers()
        self.wfile.write(b'{"id":"100"}')

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def local_server() -> Iterator[HTTPServer]:
    _Handler.paths = []
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield server
    server.shutdown()
    thread.join()
    server.server_close()


def test_real_connection_does_not_log_the_token(
    local_server: HTTPServer, caplog: pytest.LogCaptureFixture
) -> None:
    """Covers the lowest network library too, which the simulated API bypasses."""

    class ToLocalServer(httpx.HTTPTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            port = local_server.server_port
            request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=port)
            return super().handle_request(request)

    caplog.set_level(logging.DEBUG)
    inner = ToLocalServer()
    with ThreadsClient(TOKEN, http_transport=inner) as client:
        assert client.me().id == "100"
    inner.close()
    assert quote(TOKEN, safe="") in _Handler.paths[0]
    assert "httpcore" in {record.name.split(".")[0] for record in caplog.records}
    assert_clean(caplog.text)
