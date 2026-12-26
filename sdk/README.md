# threads-analytics

A read-only Python SDK for your own Threads account. It is under development and not published yet.

This version reads your profile and your posts:

```python
from datetime import datetime, timedelta, timezone

from threads_analytics import ThreadsClient

until = datetime.now(timezone.utc)
since = until - timedelta(days=7)

with ThreadsClient.from_env() as client:  # reads THREADS_API_KEY
    print(client.me().username)
    for post in client.iter_posts(since=since, until=until):
        print(post.published_at, post.media_type, post.permalink)
```

## Development

Run these from the `sdk` folder. The tests use a simulated API, so they need no token.

```bash
uv sync
bash scripts/test_step_1.sh
```
