"""The client: your account, your posts and their stats."""

from __future__ import annotations

import math
import random
import re
import time
import warnings
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from types import TracebackType
from typing import Any, Self
from urllib.parse import parse_qs, urlsplit

import httpx
from pydantic import SecretStr

from .auth import DEFAULT_TOKEN_VARIABLE, EnvToken, StaticToken, TokenProvider
from .errors import (
    AuthenticationError,
    InvalidInputError,
    InvalidRecordWarning,
    InvalidRequestError,
    NetworkError,
    NotFoundError,
    PaginationError,
    RateLimitError,
    RequestBudgetError,
    ResponseFormatError,
    ThreadsError,
    TokenError,
    UnreliableMetricWarning,
)
from .insights import (
    Item,
    clicks_by_link,
    metric_items,
    read_groups,
    single_count,
    views_by_day,
)
from .models import (
    ACCOUNT_METRICS,
    BREAKDOWNS,
    LIKES_WARNING,
    POST_METRICS,
    Account,
    AccountInsights,
    DailyCount,
    Demographics,
    FollowerCount,
    InvalidRecord,
    LinkClicks,
    MetricStatus,
    MetricValue,
    Post,
    PostFailure,
    PostInsights,
    PostInsightsBatch,
    PostPage,
    PostThread,
    RefreshedToken,
    TokenInfo,
)
from .transport import API_VERSION, REFRESH_URL, Clock, Transport, utc_now

ACCOUNT_FIELDS = "id,username,name,threads_biography,is_verified"
POST_FIELDS = (
    "id,timestamp,media_type,username,permalink,shortcode,text,topic_tag,"
    "is_quote_post,has_replies,link_attachment_url"
)
REPLY_FIELDS = f"{POST_FIELDS},root_post,replied_to"
EARLIEST_POSTS = datetime.fromtimestamp(1688540400, UTC)
"""The earliest start date Threads accepts for a list of posts."""
EARLIEST_ACCOUNT_STATS = datetime.fromtimestamp(1712991600, UTC)
"""The earliest start date Meta documents. In practice Threads goes back two years."""
MAX_PAGE_SIZE = 100

_STOPS_EVERYTHING = (AuthenticationError, TokenError, RateLimitError, RequestBudgetError)
"""Errors that every following request would run into as well."""


class ThreadsClient:
    """Reads your own Threads account. It cannot publish, change or delete anything.

    The one thing it can ask Threads to renew is its own token, with refresh_token().
    """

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
        self._tokens = tokens
        self._owner: tuple[SecretStr, str] | None = None
        self._likes_warning_shown = False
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
        token = self._tokens.get_token()
        account = Account.from_api(self._transport.get("me", {"fields": ACCOUNT_FIELDS}))
        self._owner = (token, account.id)
        return account

    def _account_id(self) -> str:
        """The ID that goes on every reading. Asked again only when the token changes."""
        if self._owner is None or self._owner[0] != self._tokens.get_token():
            return self.me().id
        return self._owner[1]

    def token_info(self) -> TokenInfo:
        """The permissions and the end date of the token."""
        return TokenInfo.from_api(self._transport.get("debug_token", {}).get("data"))

    def refresh_token(self) -> RefreshedToken:
        """Ask Threads for a token that is valid for another 60 days.

        The token must be a 60-day token that is at least 24 hours old and has not expired. The
        SDK doesn't store the result, and this client keeps using the token it has. Save the new
        one where your token comes from.
        """
        body = self._transport.get(REFRESH_URL, {"grant_type": "th_refresh_token"})
        # Hidden at once, so that no error report can show it.
        token = body["access_token"] = SecretStr(str(body.get("access_token") or ""))
        seconds = body.get("expires_in")
        if type(seconds) is not int or seconds <= 0:
            raise ResponseFormatError("Threads sent a refreshed token without a valid end date.")
        try:
            token = StaticToken(token).get_token()
        except TokenError:
            raise ResponseFormatError("Threads did not send a refreshed token.") from None
        return RefreshedToken(token=token, expires_at=self._clock() + timedelta(seconds=seconds))

    def get_post(self, post_id: str) -> Post:
        """One post by its ID."""
        return Post.from_api(self._transport.get(_checked_id(post_id), {"fields": POST_FIELDS}))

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

    def iter_replies(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        page_size: int = 50,
    ) -> Iterator[Post]:
        """Your own replies, newest first, to your posts and to other people's.

        They are not part of iter_posts. This may need the threads_read_replies permission.
        """
        return self._posts(self._list("me/replies", REPLY_FIELDS, since, until, page_size))

    def get_thread(
        self, post: Post | str, *, within: timedelta = timedelta(hours=24)
    ) -> PostThread:
        """A post and the replies of yours that continue it.

        Each part is your earliest reply to the part before it. Only replies published
        `within` this time after the first part are considered.
        """
        if not isinstance(within, timedelta) or within <= timedelta(0):
            raise InvalidInputError("within must be a timedelta above zero.")
        root = post if isinstance(post, Post) else self.get_post(post)
        if root.is_repost:
            raise InvalidInputError("A repost has no thread of its own.")
        if root.replied_to_id is not None:
            raise InvalidInputError("This is a reply. Pass the first post of the thread.")
        end = min(root.published_at + within, self._clock())
        if end - root.published_at < timedelta(seconds=1):
            return PostThread(parts=(root,))

        replies = self._posts(
            self._list("me/replies", REPLY_FIELDS, root.published_at, end, MAX_PAGE_SIZE)
        )
        next_part: dict[str, Post] = {}
        for reply in sorted(replies, key=lambda reply: (reply.published_at, int(reply.id))):
            if reply.replied_to_id is not None:
                next_part.setdefault(reply.replied_to_id, reply)
        parts = [root]
        while (following := next_part.pop(parts[-1].id, None)) is not None:
            parts.append(following)
        return PostThread(parts=tuple(parts))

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
        return self._list("me/threads", POST_FIELDS, since, until, page_size, after)

    def _list(
        self,
        path: str,
        fields: str,
        since: datetime | None,
        until: datetime | None,
        page_size: int,
        after: str | None = None,
    ) -> Iterator[PostPage]:
        if type(page_size) is not int or not 1 <= page_size <= MAX_PAGE_SIZE:
            raise InvalidInputError(f"page_size must be from 1 to {MAX_PAGE_SIZE}.")
        if after is not None and not after:
            raise InvalidInputError("after can't be empty.")
        params: dict[str, str | int] = {"fields": fields, "limit": page_size}
        params.update(self._window(since, until, EARLIEST_POSTS))
        # Checked here and not in the generator, so a mistake shows up at once.
        return self._pages(path, params, after)

    def _window(
        self, since: datetime | None, until: datetime | None, earliest: datetime
    ) -> dict[str, int]:
        for name, value in (("since", since), ("until", until)):
            if value is not None and (not isinstance(value, datetime) or value.utcoffset() is None):
                raise InvalidInputError(f"{name} must be a datetime with a time zone.")
        window = {}
        if since is not None:
            if since < earliest:
                raise InvalidInputError(
                    f"since can't be before {earliest:%Y-%m-%d %H:%M} UTC, "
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

    def _pages(
        self, path: str, params: dict[str, str | int], after: str | None
    ) -> Iterator[PostPage]:
        used = {after} if after else set()
        seen: set[str] = set()
        while True:
            body = self._transport.get(path, {**params, **({"after": after} if after else {})})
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

    def post_insights(self, post: Post | str) -> PostInsights:
        """The stats of one post right now.

        A repost has no stats, so its metrics are `not_applicable`. That is only known when you
        pass the Post. For the ID of a repost, they are `missing`.
        """
        post_id, is_repost = _post_and_kind(post)
        reading = self._read_post(self._account_id(), post_id, is_repost)
        self._warn_about_likes([reading])
        return reading

    def post_insights_many(self, posts: Iterable[Post | str]) -> PostInsightsBatch:
        """The stats of many posts, one request each. One failed post doesn't lose the others.

        Reading stops early when no further request can work, such as after an expired token,
        a rate limit or two network failures in a row. The posts not reached are then listed in
        `failures` with `attempted=False`.
        """
        if isinstance(posts, str | Post):
            raise InvalidInputError("posts must be a list. Use post_insights for a single post.")
        wanted = dict(_post_and_kind(post) for post in posts)
        if not wanted:
            return PostInsightsBatch(insights=())
        account_id = self._account_id()
        insights: list[PostInsights] = []
        failures: list[PostFailure] = []
        stopped: ThreadsError | None = None
        network_failures = 0
        for post_id, is_repost in wanted.items():
            attempted = stopped is None
            error = stopped
            if attempted:
                try:
                    insights.append(self._read_post(account_id, post_id, is_repost))
                    network_failures = 0
                    continue
                except ThreadsError as err:
                    error = err
                network_failures = network_failures + 1 if isinstance(error, NetworkError) else 0
                if isinstance(error, _STOPS_EVERYTHING) or network_failures == 2:
                    stopped = error
            failures.append(
                PostFailure(
                    post_id=post_id,
                    error=type(error).__name__,
                    message=str(error),
                    attempted=attempted,
                )
            )
        self._warn_about_likes(insights)
        return PostInsightsBatch(insights=tuple(insights), failures=tuple(failures))

    def _read_post(self, account_id: str, post_id: str, is_repost: bool) -> PostInsights:
        reasons: dict[str, str] = {}
        if is_repost:
            absent = MetricValue(status=MetricStatus.NOT_APPLICABLE)
            metrics = dict.fromkeys(POST_METRICS, absent)
        else:
            items, reasons = self._metrics(f"{post_id}/insights", POST_METRICS, {})
            metrics = {name: _count(name, items, reasons) for name in POST_METRICS}
        return PostInsights(
            account_id=account_id,
            post_id=post_id,
            observed_at=self._clock(),
            metrics=metrics,
            reasons=reasons,
        )

    def _warn_about_likes(self, readings: Sequence[PostInsights]) -> None:
        if not self._likes_warning_shown and any(reading.warnings for reading in readings):
            self._likes_warning_shown = True
            warnings.warn(LIKES_WARNING, UnreliableMetricWarning, stacklevel=3)

    def account_insights(
        self,
        *,
        since: datetime,
        until: datetime | None = None,
        metrics: Sequence[str] = ACCOUNT_METRICS,
    ) -> AccountInsights:
        """The stats of the whole account over a period, which ends now if `until` is left out.

        Threads keeps about two years. A period that starts earlier is refused with an error and
        never shortened. A single metric that Threads refuses is `unsupported`.
        """
        if since is None:
            raise InvalidInputError("since must be a datetime with a time zone.")
        names = _checked_names(metrics, ACCOUNT_METRICS, "metrics")
        window = self._window(
            since, until if until is not None else self._clock(), EARLIEST_ACCOUNT_STATS
        )
        account_id = self._account_id()
        items, reasons = self._metrics(f"{account_id}/threads_insights", names, window)
        counts = {name: _count(name, items, reasons) for name in names}
        start, end = (datetime.fromtimestamp(window[key], UTC) for key in ("since", "until"))
        days: tuple[DailyCount, ...] = ()
        links: tuple[LinkClicks, ...] = ()
        if "views" in items:
            counts["views"], days = views_by_day(items["views"], start, end)
        if "clicks" in items:
            counts["clicks"], links = clicks_by_link(items["clicks"], self._tokens.get_token())
        return AccountInsights(
            account_id=account_id,
            observed_at=self._clock(),
            since=start,
            until=end,
            metrics=counts,
            reasons=reasons,
            views_by_day=days,
            clicks_by_link=links,
        )

    def follower_count(self) -> FollowerCount:
        """Your followers right now."""
        account_id = self._account_id()
        items, _ = self._metrics(f"{account_id}/threads_insights", ("followers_count",), {})
        return FollowerCount(
            account_id=account_id,
            observed_at=self._clock(),
            followers=_count("followers_count", items, {}),
        )

    def follower_demographics(
        self, breakdown: str, *, followers: FollowerCount | None = None
    ) -> Demographics:
        """Your followers by `country`, `city`, `age` or `gender`. Needs at least 100 followers.

        followers: the result of follower_count(), to save a request when you read several.
        """
        _checked_names((breakdown,), BREAKDOWNS, "breakdown")
        total = followers if followers is not None else self.follower_count()
        account_id = self._account_id()
        if total.account_id != account_id:
            raise InvalidInputError("followers is from another account.")
        items, _ = self._metrics(
            f"{account_id}/threads_insights", ("follower_demographics",), {"breakdown": breakdown}
        )
        groups = read_groups(items.get("follower_demographics"), breakdown, total.followers.value)
        return Demographics(
            account_id=account_id,
            observed_at=self._clock(),
            breakdown=breakdown,
            status=MetricStatus.OK if groups else MetricStatus.MISSING,
            groups=groups,
            followers=total.followers,
        )

    def _metrics(
        self, path: str, names: Sequence[str], params: Mapping[str, str | int]
    ) -> tuple[dict[str, Item], dict[str, str]]:
        """What Threads returned per metric, and why it refused the others.

        Threads refuses a whole request because of one metric. They are then read one by one.
        """
        try:
            body = self._transport.get(path, {"metric": ",".join(names), **params})
            return metric_items(body), {}
        except NotFoundError:
            raise
        except InvalidRequestError as err:
            if len(names) == 1:
                raise
            refusal = err
        items: dict[str, Item] = {}
        reasons: dict[str, str] = {}
        for name in names:
            try:
                items.update(metric_items(self._transport.get(path, {"metric": name, **params})))
            except NotFoundError:
                raise
            except InvalidRequestError as err:
                reasons[name] = str(err)
        if len(reasons) == len(names):
            raise refusal  # the request itself is wrong, such as its dates
        return items, reasons


def _count(name: str, items: Mapping[str, Item], reasons: Mapping[str, str]) -> MetricValue:
    if name in reasons:
        return MetricValue(status=MetricStatus.UNSUPPORTED)
    return single_count(items.get(name))


def _checked_id(post_id: object) -> str:
    if not isinstance(post_id, str) or not re.fullmatch(r"[0-9]+", post_id):
        raise InvalidInputError("post_id must be text with digits only, such as '1789'.")
    return post_id


def _post_and_kind(post: object) -> tuple[str, bool]:
    if isinstance(post, Post):
        return post.id, post.is_repost
    return _checked_id(post), False


def _checked_names(names: Sequence[str], allowed: Sequence[str], what: str) -> tuple[str, ...]:
    if isinstance(names, str) or not names or any(name not in allowed for name in names):
        raise InvalidInputError(f"{what} can only be: {', '.join(allowed)}.")
    return tuple(dict.fromkeys(names))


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
