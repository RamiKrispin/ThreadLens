"""The client: your account and your posts."""

from __future__ import annotations

import math
import random
import re
import time
import warnings
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Self
from urllib.parse import parse_qs, urlsplit

import httpx
from pydantic import SecretStr

from .auth import DEFAULT_TOKEN_VARIABLE, EnvToken, StaticToken, TokenProvider
from .errors import (
    InvalidInputError,
    InvalidRecordWarning,
    PaginationError,
    ResponseFormatError,
)
from .models import Account, InvalidRecord, Post, PostPage
from .transport import API_VERSION, Clock, Transport, utc_now

ACCOUNT_FIELDS = "id,username,name,threads_biography,is_verified"
POST_FIELDS = (
    "id,timestamp,media_type,username,permalink,shortcode,text,topic_tag,"
    "is_quote_post,has_replies,link_attachment_url"
)
EARLIEST_POSTS = datetime.fromtimestamp(1688540400, UTC)
"""The earliest start date Threads accepts for a list of posts."""
MAX_PAGE_SIZE = 100


class ThreadsClient:
    """Reads your own Threads account. It cannot publish, change or delete anything."""

    def __init__(
        self,
        access_token: str | SecretStr | TokenProvider,
        *,
        api_version: str = API_VERSION,
        connect_timeout: float = 5.0,
        read_timeout: float = 20.0,
        max_retries: int = 3,
        max_wait: float = 60.0,
        max_requests: int | None = None,
        http_transport: httpx.BaseTransport | None = None,
        clock: Clock = utc_now,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        """Create a client.

        max_retries: extra attempts after a temporary failure.
        max_wait: longest single wait in seconds. If Threads asks for more, the error is raised.
        max_requests: stop after this many requests, counting retries. None means no limit.
        http_transport, clock, sleep, jitter: replaceable parts, mainly for tests. The client
        does not close an http_transport that you pass in.
        """
        tokens: TokenProvider
        if isinstance(access_token, str | SecretStr):
            tokens = StaticToken(access_token)
        elif isinstance(access_token, TokenProvider):
            tokens = access_token
        else:
            raise InvalidInputError("access_token must be text or an object with get_token().")
        self._clock = clock
        self._transport = Transport(
            tokens,
            api_version=api_version,
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
            max_retries=max_retries,
            max_wait=max_wait,
            max_requests=max_requests,
            http_transport=http_transport,
            clock=clock,
            sleep=sleep,
            jitter=jitter,
        )

    @classmethod
    def from_env(cls, variable: str = DEFAULT_TOKEN_VARIABLE, **options: Any) -> Self:
        """Create a client with the token in an environment variable."""
        tokens = EnvToken(variable)
        tokens.get_token()  # report a missing token now, not at the first request
        return cls(tokens, **options)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._transport.close()

    @property
    def requests_sent(self) -> int:
        """Requests sent so far, counting retries."""
        return self._transport.requests_sent

    def me(self) -> Account:
        """The account that owns the token."""
        return Account.from_api(self._transport.get("me", {"fields": ACCOUNT_FIELDS}))

    def get_post(self, post_id: str) -> Post:
        """One post by its ID."""
        if not isinstance(post_id, str) or not re.fullmatch(r"[0-9]+", post_id):
            raise InvalidInputError("post_id must be text with digits only, such as '1789'.")
        return Post.from_api(self._transport.get(post_id, {"fields": POST_FIELDS}))

    def iter_posts(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        page_size: int = 50,
    ) -> Iterator[Post]:
        """Your posts, newest first, each one once. Pages are read as you go.

        since and until need a time zone. Without them, the full history is read. A post that
        can't be read is skipped with an InvalidRecordWarning.
        """
        return self._posts(self.iter_post_pages(since=since, until=until, page_size=page_size))

    @staticmethod
    def _posts(pages: Iterator[PostPage]) -> Iterator[Post]:
        for page in pages:
            for record in page.invalid:
                warnings.warn(
                    f"Skipped post {record.id or 'without an ID'}: {record.reason}",
                    InvalidRecordWarning,
                    stacklevel=2,
                )
            yield from page.posts

    def iter_post_pages(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        page_size: int = 50,
        after: str | None = None,
    ) -> Iterator[PostPage]:
        """Your posts one page at a time, with the cursor to continue from.

        To resume, pass the last page's next_cursor as `after`, with the same dates. A post that
        appears on two pages is returned once per call.
        """
        if type(page_size) is not int or not 1 <= page_size <= MAX_PAGE_SIZE:
            raise InvalidInputError(f"page_size must be from 1 to {MAX_PAGE_SIZE}.")
        if after is not None and not after:
            raise InvalidInputError("after can't be empty.")
        params: dict[str, str | int] = {"fields": POST_FIELDS, "limit": page_size}
        params.update(self._window(since, until))
        # Checked here and not in the generator, so a mistake shows up at once.
        return self._pages(params, after)

    def _window(self, since: datetime | None, until: datetime | None) -> dict[str, int]:
        for name, value in (("since", since), ("until", until)):
            if value is not None and (not isinstance(value, datetime) or value.utcoffset() is None):
                raise InvalidInputError(f"{name} must be a datetime with a time zone.")
        window = {}
        if since is not None:
            if since < EARLIEST_POSTS:
                raise InvalidInputError(
                    f"since can't be before {EARLIEST_POSTS:%Y-%m-%d %H:%M} UTC, "
                    "the earliest date Threads accepts."
                )
            window["since"] = math.ceil(since.timestamp())
        if until is not None:
            if until > self._clock():
                raise InvalidInputError("until can't be in the future.")
            window["until"] = math.floor(until.timestamp())
        if since is not None and until is not None and window["since"] >= window["until"]:
            raise InvalidInputError("since must be at least one second before until.")
        return window

    def _pages(self, params: dict[str, str | int], after: str | None) -> Iterator[PostPage]:
        used = {after} if after else set()
        seen: set[str] = set()
        while True:
            body = self._transport.get(
                "me/threads", {**params, **({"after": after} if after else {})}
            )
            records = body.get("data")
            if not isinstance(records, list):
                raise ResponseFormatError("The list of posts has no data.")
            cursor, has_next = _next_cursor(body.get("paging"))
            repeated = cursor in used
            if not records and (not has_next or repeated):
                cursor = None  # an empty last page

            posts, invalid = [], []
            for record in records:
                try:
                    post = Post.from_api(record)
                except ResponseFormatError as err:
                    invalid.append(InvalidRecord(id=_record_id(record), reason=str(err)))
                    continue
                if post.id not in seen:
                    seen.add(post.id)
                    posts.append(post)
            yield PostPage(posts=tuple(posts), invalid=tuple(invalid), next_cursor=cursor)

            if cursor is None:
                return
            if repeated:
                raise PaginationError(
                    "Threads returned the same page cursor twice, so the list is incomplete."
                )
            used.add(cursor)
            after = cursor


def _next_cursor(paging: object) -> tuple[str | None, bool]:
    """The cursor of the next page, and whether Threads also gave a link to it.

    The link contains the access token. Only its cursor is used, and the link is dropped here.
    """
    if not isinstance(paging, dict):
        return None, False
    link = paging.get("next")
    has_next = isinstance(link, str) and bool(link)
    cursors = paging.get("cursors")
    cursor = cursors.get("after") if isinstance(cursors, dict) else None
    if not cursor and has_next:
        cursor = next(iter(parse_qs(urlsplit(str(link)).query).get("after", [])), None)
        if not cursor:
            raise PaginationError("Threads announced another page without a cursor for it.")
    return (cursor if isinstance(cursor, str) and cursor else None), has_next


def _record_id(record: object) -> str | None:
    value = record.get("id") if isinstance(record, dict) else None
    return value if isinstance(value, str) and re.fullmatch(r"[0-9]+", value) else None
