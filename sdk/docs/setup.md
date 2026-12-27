# Set up your Threads token

This guide takes you from nothing to your first stats. You need:

- a Threads account
- a Facebook account, to sign in to Meta's developer site
- Python 3.11 or newer, on macOS or Linux

Reading your own stats needs no review by Meta. Each person uses their own Meta app and token, and nothing goes through anyone else's server.

Meta changes its pages from time to time, so a button may have a slightly different name. Checked in December 2026 against [Meta's documentation](https://developers.facebook.com/documentation/threads/get-started). Meta does not document the token button in step 4, so that step follows other people's guides.

## 1. Install the SDK

```bash
python3 -m venv threads-env
source threads-env/bin/activate
pip install "threads-analytics[pandas] @ git+https://github.com/RamiKrispin/ThreadLens#subdirectory=sdk"
```

Leave out `[pandas]` if you don't need tables.

## 2. Create a Meta app

1. Open [Create an app](https://developers.facebook.com/apps/creation/). Register as a developer if Meta asks you to.
2. Enter a name and your email address.
3. Choose the use case **Access the Threads API**.
4. For the business portfolio, choose that you don't want to connect one yet.
5. Finish, and go to the dashboard.
6. Open **Use cases**, then **Customize** next to the Threads use case. Add these permissions:

| Permission | What it is for |
|---|---|
| `threads_basic` | Your profile and posts. It is always included |
| `threads_manage_insights` | Stats |
| `threads_read_replies` | Your replies and multi-part threads. Optional |

## 3. Add your account as a tester

1. In the dashboard, open **App roles > Roles**, choose **Add People**, then **Threads Tester**, and enter your Threads username.
2. In Threads, signed in to that account, open **Settings > Account > Website permissions > Invites** and accept.

## 4. Create a token

1. In the dashboard, open **Use cases > Customize > Settings** for the Threads use case.
2. Find **User Token Generator** and choose **Generate Access Token** next to your account. Sign in to Threads with the same account, and allow all the permissions you added.
3. Copy the token. Treat it like a password: don't put it in code, in a chat or in a repository.
4. Run this in your terminal, paste the token and press Enter. Nothing appears while you paste, and the token does not end up in your command history.

```bash
read -rs THREADS_API_KEY && export THREADS_API_KEY
```

5. Check it:

```bash
threads-analytics doctor
```

If **End date** says the token works for about 60 days, save it for later and go to step 6:

```bash
(umask 077 && printf '%s' "$THREADS_API_KEY" > ~/.threads-token)
```

If it says the token is short-lived, continue with step 5.

## 5. Exchange a short-lived token for a 60-day token

Do this before the short-lived token expires, usually within an hour. You need the **Threads app secret** from the same Settings page. It is not the secret of the Meta app itself.

Save this as `exchange_token.py`:

```python
import os
from getpass import getpass
from pathlib import Path

import httpx

token = os.environ["THREADS_API_KEY"].strip()
secret = getpass("Threads app secret: ").strip()
answer = httpx.get(
    "https://graph.threads.com/access_token",
    params={
        "grant_type": "th_exchange_token",
        "client_secret": secret,
        "access_token": token,
    },
)
body = answer.json()
if "access_token" not in body:
    reason = body.get("error", {}).get("message", "no reason given")
    raise SystemExit("Threads refused: " + reason.replace(token, "[token]"))

file = Path.home() / ".threads-token"
file.touch(mode=0o600)  # only you can read it
file.write_text(body["access_token"])
print(f"Saved in {file}. The token works for {body['expires_in'] // 86400} days.")
```

Run it, load the new token and check again:

```bash
python exchange_token.py
export THREADS_API_KEY="$(cat ~/.threads-token)"
threads-analytics doctor
```

The secret is needed only here. The SDK never asks for it.

## 6. Read your first stats

Save this as `first_stats.py` and run `python first_stats.py`:

```python
from datetime import datetime, timedelta, timezone

from threads_analytics import ThreadsClient, post_kpis

now = datetime.now(timezone.utc)
with ThreadsClient.from_env() as client:  # reads THREADS_API_KEY
    month = client.account_insights(since=now - timedelta(days=30), until=now)
    posts = [
        post for post in client.iter_posts(since=now - timedelta(days=30)) if not post.is_repost
    ]
    batch = client.post_insights_many(posts[:10])

print("Views in 30 days:", month.count("views"))
print("Replies in 30 days:", month.count("replies"))
for stats in batch.insights:
    kpis = post_kpis(stats)
    rate = "no rate" if kpis.engagement_rate is None else f"{kpis.engagement_rate:.2%}"
    print(kpis.post_id, kpis.views, "views,", rate, "engagement")
```

A warning about likes is expected. The [README](https://github.com/RamiKrispin/ThreadLens/blob/main/sdk/README.md#know-these-numbers) explains it and the other numbers.

In a new terminal, activate the environment and load the token again:

```bash
source threads-env/bin/activate
export THREADS_API_KEY="$(cat ~/.threads-token)"
```

## Renew the token

A token ends after 60 days, and an expired one can't be renewed. Renew it at any time from 24 hours after it was created:

```python
from pathlib import Path

from threads_analytics import ThreadsClient

with ThreadsClient.from_env() as client:
    renewed = client.refresh_token()

file = Path.home() / ".threads-token"
file.touch(mode=0o600)
file.write_text(renewed.token.get_secret_value())
print("The token works until", renewed.expires_at)
```

If your profile is private, you also have to allow the app again every 90 days, by creating a new token.

## If something goes wrong

Start with `threads-analytics doctor`. It says what is wrong and never shows the token.

| Problem | What to do |
|---|---|
| Your account is not next to the token button, or the invitation is "not accepted" | Accept it in Threads (step 3), signed in to the right account. It can take a while to arrive |
| The tester can't be added | Some people solved this by linking Threads, Instagram and Facebook in Meta's Accounts Center |
| "Does not match tester profile" | You are signed in to Threads with another account |
| Permission needed | Add the permission (step 2), then create a new token |
| The exchange is refused | Use the Threads app secret, not the Meta app secret, and a token that has not expired |
| The token has expired | Create a new one (step 4) |
