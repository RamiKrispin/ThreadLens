# threads-analytics

A Python SDK that reads the stats of your own Threads account and calculates KPIs. It never publishes, changes or deletes anything.

- **Private:** your token and stats stay on your computer. The SDK talks only to Threads and sends no usage data.
- **No history:** Threads gives current totals, and the SDK stores nothing.
- **Unofficial:** it uses Meta's official Threads API, but is not made or supported by Meta.

## Install

You need Python 3.11 or newer. The package is not on PyPI yet, so install it from GitHub:

```bash
pip install "threads-analytics @ git+https://github.com/RamiKrispin/ThreadLens#subdirectory=sdk"
```

It is tested on macOS and Linux, not on Windows.

## Get a token

You need a 60-day Threads user token for your own account. The [setup guide](https://github.com/RamiKrispin/ThreadLens/blob/main/sdk/docs/setup.md) shows how to get one, step by step. Put it in the environment variable `THREADS_API_KEY`, then check your setup:

```bash
threads-analytics doctor
```

It checks the token, its end date and permissions, and says how to solve each problem. It never shows the token. If yours is in another variable, add `--variable NAME`.

## First stats

```python
from datetime import datetime, timedelta, timezone

from threads_analytics import ThreadsClient, compare_periods, post_kpis

now = datetime.now(timezone.utc)
month = timedelta(days=30)

with ThreadsClient.from_env() as client:  # reads THREADS_API_KEY
    posts = [p for p in client.iter_posts(since=now - month, until=now) if not p.is_repost]
    batch = client.post_insights_many(posts)
    this_month = client.account_insights(since=now - month, until=now)
    last_month = client.account_insights(since=now - 2 * month, until=now - month)

for stats in batch.insights:
    kpis = post_kpis(stats)
    print(kpis.post_id, kpis.views, kpis.engagements, kpis.engagement_rate)
for failure in batch.failures:
    print(failure.post_id, failure.message)
print(compare_periods(this_month, last_month).change("views"))
```

To read several accounts, use one client per account, each with its own token: `ThreadsClient.from_env("SECOND_ACCOUNT")`. `ThreadsClient(token)` also accepts a token from your own secret manager.

## Renew the token

A token works for 60 days. From 24 hours after it was created, `client.refresh_token()` returns one for another 60 days:

```python
with ThreadsClient.from_env() as client:
    renewed = client.refresh_token()
print(renewed.expires_at)  # the new token is in renewed.token.get_secret_value()
```

The SDK doesn't store the new token, so save it where your token comes from. The [setup guide](https://github.com/RamiKrispin/ThreadLens/blob/main/sdk/docs/setup.md#renew-the-token) has an example. Renewal has not been tested on a real account yet.

## What it reads

| Method | Returns |
|---|---|
| `me()` | Your profile |
| `iter_posts()`, `get_post()` | Your posts |
| `iter_replies()` | Your own replies |
| `get_thread()` | A post and the replies of yours that continue it |
| `post_insights()`, `post_insights_many()` | Stats of one post or many |
| `account_insights()` | Views by day, engagement totals and clicks per link for a period |
| `follower_count()` | Followers now |
| `follower_demographics()` | Followers by country, city, age or gender |
| `token_info()` | The token's permissions and end date |

Stats need the `threads_manage_insights` permission, and replies and threads may need `threads_read_replies`.

## What it calculates

These functions send no requests. Rates are fractions, so 0.05 means 5%.

| Function | Result |
|---|---|
| `post_kpis` | Engagements, and engagement, conversation and amplification rates |
| `compare_with_typical` | A post against the median of your other posts |
| `thread_kpis` | A multi-part thread: totals, and how many readers each part kept |
| `account_rates` | Results per 1,000 views |
| `compare_periods` | A period against the one before |
| `daily_views` | Views per day with a 7-day average |
| `growth`, `growth_series`, `follower_growth`, `demographics_change` | Changes between readings you saved |
| `post_milestones` | A post at 1, 6, 12, 24 and 48 hours and 7 days, from readings you saved |
| `posts_per_week` | How often you post |

## Know these numbers

- **Likes of single posts are far too low.** In one check, Threads returned about 5% of the likes the app showed. The SDK returns the number with a warning and leaves likes out of engagements. Add them with `post_kpis(stats, app_likes=120)`.
- **Account views** are called profile views by Meta, but seem to include views of your posts.
- **Missing is never zero.** Every stat has a `status`, and its value is `None` unless the status is `ok`.
- **No history.** Threads gives current totals for posts and followers. The SDK stores nothing, so save the readings yourself to see growth.
- **Days** start at midnight Pacific time. Meta calls the time of a day `end_time`, but it is the start of that day. The day already under way when a period starts is left out, so no day is counted twice.
- **Account stats** go back about two years. Threads refuses older periods, and the SDK never shortens yours.

## Tables

Every result with stats has `to_rows()`, a list of flat dictionaries. With pandas installed, `to_dataframe(result)` gives a typed table. Both `to_rows` and `to_dataframe` also accept a list of results.

## When something fails

Every error is a `ThreadsError`, and none contains the token. The most useful ones:

| Error | Meaning |
|---|---|
| `TokenError` | The token is not set or is malformed |
| `AuthenticationError` | The token has expired or was revoked |
| `PermissionDeniedError` | The token lacks a permission |
| `RateLimitError` | Too many requests. `retry_after` may hold the seconds to wait |
| `NetworkError`, `ServerError` | A temporary problem that remained after retrying |
| `InvalidInputError` | An argument is wrong, and nothing was sent |

## Development

Run these from the `sdk` folder. The tests use a simulated API, so they need no token.

```bash
uv sync
uv run pytest
bash scripts/test_step_4.sh
```

The last one also checks code style, types, and a clean installation. GitHub runs the same checks on macOS and Linux for every pull request that changes the SDK.

`scripts/test_step_3.sh` compares the SDK with the notebooks on your real account. It needs `THREADS_API_KEY` and only reads.

[Changes](https://github.com/RamiKrispin/ThreadLens/blob/main/sdk/CHANGELOG.md) · [MIT license](https://github.com/RamiKrispin/ThreadLens/blob/main/sdk/LICENSE)
