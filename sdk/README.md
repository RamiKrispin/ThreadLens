# threads-analytics

A read-only Python SDK for your own Threads account. It is under development and not published yet.

This version reads your profile, your posts, their stats and your account's stats, and calculates KPIs:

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

## Check your setup

```bash
uv run threads-analytics doctor
```

It reads the token from `THREADS_API_KEY`, or from another variable with `--variable NAME`. It checks the token, its end date and permissions, and says how to solve each problem. It never shows the token.

A token works for 60 days. From 24 hours after it was created, you can renew it for another 60 days:

```python
renewed = client.refresh_token()
save_somewhere_safe(renewed.token.get_secret_value())  # your own function
print(renewed.expires_at)
```

The SDK doesn't store the new token, and the client keeps using the one it has. If your profile is private, you also have to approve the app again after 90 days.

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

Every result with stats has `to_rows()`, a list of flat dictionaries. With `pip install "threads-analytics[pandas]"`, `to_dataframe(result)` gives a typed table. Both `to_rows` and `to_dataframe` also accept a list of results.

## Development

Run these from the `sdk` folder. The tests use a simulated API, so they need no token.

```bash
uv sync
bash scripts/test_step_2.sh
```

`scripts/test_step_3.sh` also compares the SDK with the notebooks on your real account. It needs `THREADS_API_KEY` and only reads.
