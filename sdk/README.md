# threads-analytics

A small Python SDK that reads the stats of your own Threads account and turns them into KPIs.

- **Read-only:** it never publishes, changes or deletes anything.
- **Private:** it talks only to Threads, and your token and stats stay on your computer.
- **Unofficial:** it uses Meta's official Threads API, but is not made or supported by Meta.

## Requirements

- Python 3.11 or newer, on macOS or Linux
- A Threads account
- A Threads access token for that account (see [Set up your token](#set-up-your-token))

## Install

From GitHub:

```bash
pip install "threads-analytics @ git+https://github.com/RamiKrispin/ThreadLens#subdirectory=sdk"
```

Or from a local copy:

```bash
git clone https://github.com/RamiKrispin/ThreadLens
pip install ./ThreadLens/sdk
```

## Set up your token

1. Follow the [setup guide](docs/setup.md) to create a token. It works for 60 days.
2. Put it in an environment variable, and keep it out of your code:

   ```bash
   export THREADS_API_KEY="your-token"
   ```

3. Check that everything works:

   ```bash
   threads-analytics doctor
   ```

## Example: pull a few KPIs

```python
from datetime import datetime, timedelta, timezone

from threads_analytics import ThreadsClient, post_kpis

now = datetime.now(timezone.utc)
week_ago = now - timedelta(days=7)

with ThreadsClient.from_env() as client:  # reads THREADS_API_KEY
    account = client.account_insights(since=week_ago, until=now)
    followers = client.follower_count()
    posts = [post for post in client.iter_posts(since=week_ago) if not post.is_repost]
    stats = client.post_insights_many(posts)

print("Views:", account.count("views"))
print("Replies:", account.count("replies"))
print("Followers:", followers.followers.value)

for post in stats.insights:
    kpis = post_kpis(post)
    print(kpis.post_id, kpis.views, kpis.engagement_rate)  # 0.05 means 5%
```

The output looks like this (made-up numbers):

```text
Views: 12500
Replies: 84
Followers: 1500
18000000000000001 1000 0.01
18000000000000002 2400 0.035
```

You may see a warning about likes. Threads returns far too few of them for single posts, so the engagement rate leaves them out.

## Learn more

- [Setup guide](docs/setup.md): create, check and renew a token
- [Reference](docs/reference.md): everything the SDK reads and calculates, what the numbers mean, errors and development
- [Changelog](CHANGELOG.md)

## License

[MIT](LICENSE)
