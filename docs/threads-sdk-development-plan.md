# Threads analytics SDK — development plan

**Handoff to a coding agent · 25 December 2026 · Target: v0.1.0**

Build a read-only Python SDK and a small command-line collector for the author's own Threads account. The deliverable is a local, queryable history of posts, engagement and account metrics. A successful run can answer: *Which of my posts performed best at the same age, and how much evidence do I have for that comparison?*

## 1. Start here

**First task:** Build a completely offline path from two synthetic pages of posts and two insight responses to a DuckDB file. Run it twice with the same run ID. Prove that the second run creates no duplicate posts or snapshots. Only then connect a real account.

Instructions for the implementing agent:

1. Inspect the target repository, its instructions, existing package names and dependency policy. Preserve existing conventions; scaffold a new project only if the repository is empty. Treat the names in this plan as defaults.
2. Work through the milestones in §8 in order. For every milestone, include tests, document assumptions and report the commands run, results and remaining risks. Keep changes reviewable. Do not publish a package, set up a live scheduler or request secrets in chat.
3. Use the official Threads API, not a browser scraper. Never use a real account in automated tests. A human can supply a token locally for the explicitly opted-in smoke test in §9.
4. Stop if a live response contradicts a documented contract. Capture a **synthetic, redacted** reproduction, update the adapter and tests, and record the difference. Do not silently reinterpret a missing value as zero.

**Scope decision:** “Logs” means the author's posts, aggregate interaction counts, timestamped observations and sanitized collector run records. It does not mean individual viewer identities, private activity logs, or the time of each like. No publishing, deleting, moderating, public-profile discovery, third-party reply bodies, dashboards or hosted services in v0.1.0.

**Done means:** A fresh installation can import the author's accessible posts for a bounded date range, capture present-day totals, collect new observations on a schedule, resume after interruption, and export a reproducible comparison with coverage flags. The SDK can also be used without a database.

## 2. API contract and limits

The following is based on Meta's documentation linked in §10, not a live test of this account. Pin the API version in configuration and record it on every run. Start with `https://graph.threads.com/v1.0` for data requests; Meta also documents `graph.threads.net`. Verify the chosen host and version during the smoke test. Do not silently switch versions or hosts. For ordinary API reads, use a user-token authorization header when supported. If a request requires a token parameter, construct it inside the transport and redact the entire query string from all diagnostics.

Use a Threads **user** access token. Request `threads_basic` and `threads_manage_insights`. Add `threads_read_replies` only if the user opts into importing their own replies. Counting replies on a post does not require importing reply text.

| Read operation | Request under the versioned base | Interpretation |
|---|---|---|
| Identify account | `GET /me?fields=id,username` | Bind every run to the returned app-scoped ID, not the mutable handle. |
| List authored posts | `GET /me/threads` with explicit fields, `since`, `until`, `limit`, optional `after` | Paginated inventory. Use 50 rows per page initially; documented maximum 100. |
| Read one post | `GET /{media_id}` with supported fields | Refresh metadata for an owned post; do not follow links to another author's content. |
| Fetch own replies, optional | `GET /me/replies` with explicit fields and paging | Use `root_post.id`, `replied_to.id` and ownership to identify authored continuations. Not the conversation endpoint. |
| Collect post insights | `GET /{media_id}/insights?metric=views,likes,replies,reposts,quotes,shares` | Lifetime counters per media object, not a dated series. No date filters here. |
| Collect account insights | `GET /{account_id}/threads_insights` with `metric=views,likes,replies,reposts,quotes,clicks` and a bounded range | Profile views are time-series points. Other counts are range totals, and clicks are per link. |
| Track followers | Same account endpoint with `metric=followers_count` and **no dates** | Current count, observed at collection time. No attribution to an individual post. |

**Metadata fields:** Start with `id,username,timestamp,media_type,permalink,text,topic_tag,is_quote_post,has_replies,link_attachment_url`. Probe optional fields separately if unsupported. Preserve unknown media types. Do not assume `TEXT_POST` means text only: GIFs and polls can use that type. Do not download media or store expiring media URLs. Store post text only when explicitly enabled; default to metadata only.

**Dates:** Require timezone-aware inputs. Store instants in UTC, pass integer Unix seconds, and display in a configurable IANA zone (default `America/Los_Angeles`). Default import: previous 90 days, ending at a fixed run-start instant. Reject invalid bounds. Meta specifies `1688540400` as the earliest post-list start and `1712991600` as the earliest user-insights date; account data before June 1, 2024 is not guaranteed. Never silently clip an explicit range. Preserve the requested account window and the provider's exact `end_time`, rather than assuming midnight or converting a range total into daily values.

**Metric semantics:**

- Post `views` and `shares` are marked in development. Keep an explicit zero distinct from an absent, unsupported or malformed value. A `REPOST_FACADE` can return an empty array: record it as not applicable, not as zero engagement.
- A root post's reply count covers the thread; a reply's count covers its direct replies. Account-level replies count top-level replies only. Do not sum root and child reply counts, or substitute account views for post views.
- A backfill discovers older posts and captures their **current** metrics. It cannot recreate the growth curve between publication and the first observation. Never write a snapshot at the publication time unless it was actually measured then.
- Use the account endpoint's `values[].end_time` for profile-view points, `total_value.value` for range totals and `link_total_values[]` for clicks. Filter sensitive URL components before persistence. If link URLs cannot be safely retained, use a stable local hash and document the grouping rule. Do not request follower demographics in the MVP.

## 3. Package design and public interface

**Suggested stack:** Python 3.11+, uv, httpx, Pydantic v2, DuckDB, pytest, Ruff and mypy. Use a `src/` layout, commit the lockfile, and keep the HTTP client independent of the database. Use an optional `collector` extra for DuckDB and the CLI. One synchronous client and one writer are sufficient for a personal account.

```text
pyproject.toml
src/threads_analytics/
  __init__.py       # stable public types and ThreadsClient
  client.py         # authenticated reads and pagination
  transport.py      # timeouts, retries, error mapping, redaction
  models.py         # Post, PostInsights, AccountInsights, MetricValue
  auth.py           # user-token provider protocol
  collector/
    service.py      # discover, collect, resume, reconcile
    schedule.py     # due observations, injected UTC clock
    store.py        # migrations, transactions, single-writer lock
    sql/            # versioned migrations and analytical views
    cli.py          # threads-analytics console entry point
tests/
  fixtures/         # fictional API responses, no private content
  unit/             # parsing, pagination, scheduling, redaction
  integration/      # mock HTTP transport + temporary DuckDB
  live/             # explicitly opted-in account checks
README.md
```

**Target usage** (implement these signatures; not an existing package):

```python
from datetime import datetime, timedelta, timezone
from threads_analytics import ThreadsClient

end = datetime.now(timezone.utc).replace(microsecond=0)
start = end - timedelta(days=7)
with ThreadsClient.from_env() as client:
    account = client.me()
    for post in client.iter_posts(since=start, until=end, page_size=50):
        if post.media_type != "REPOST_FACADE":
            sample = client.post_insights(post.id)
            print(post.id, sample.observed_at, sample.metrics["likes"].value)
    totals = client.account_insights(since=start, until=end)
    followers = client.follower_count()
```

- Provide `get_post(media_id)`, `iter_posts(...)`, `iter_own_replies(...)` and the methods above. Provide an internal page iterator that returns a page plus a continuation cursor for transactional collection. Iteration must be lazy; avoid loading all posts into memory.
- IDs are strings, never floats. Normalize timestamps including offsets like `+0000` into aware UTC datetimes. Require a post ID and publication time. Isolate invalid records with a safe error; do not replace them with fabricated values.
- `MetricValue` contains `value: int | None` and `status` in `ok, missing, unsupported, not_applicable, invalid`. Every requested post metric gets an entry. Accept only nonnegative integers as counts; reject booleans, negative counts and ambiguous multiple lifetime values. Preserve unknown metric names for diagnostics, not as new KPIs.
- `AccountInsights` separates dated profile points, range totals and link totals. If the provider returns a different response shape, flag a contract change. Never manufacture an `end_time`.
- Inject transport, token provider, clock, sleeper and jitter source. Fail with typed exceptions for authentication, permission, invalid input, rate limit, transient network failure and schema drift. Close owned resources on context exit.

## 4. Authentication and safe operation

1. **Personal development:** Create a Meta app with the Threads use case, configure the appropriate app role or tester, and authorize the account. Use Graph API Explorer for the initial read-only test if available. Validate both `/me` and one insights request. A token that lists posts may still lack insights access.
2. **Secret handling:** Support `THREADS_ACCESS_TOKEN` for local development and a replaceable provider backed by macOS Keychain for routine use. Keep secrets out of command arguments, files under version control, logs, tracebacks, exports and the database. Never put the app secret into the SDK or a distributed CLI.
3. **Durable access:** For a dedicated authorization service, use the documented OAuth authorization-code flow with an exact registered redirect URI, one-time state validation and explicit denial handling. Exchange the code server-side at `POST /oauth/access_token`, then exchange the short-lived token at `GET /access_token` with `grant_type=th_exchange_token`. Keep the app secret server-side. This service is not required for v0.1.0.
4. **Renewal:** Short-lived tokens normally last one hour. Long-lived tokens last 60 days; refresh with `GET /refresh_access_token` and `grant_type=th_refresh_token` only while unexpired and at least 24 hours old. Track actual expiry from the token response, alert seven days before expiry, and atomically replace the token on success. Track permission expiry separately: a private profile can require renewed consent even after refresh. If access is revoked or expired, stop collection and request reauthorization.
5. **Privacy:** Keep the database, logs and exports in a private directory. Use restrictive permissions. Store neither raw API payloads nor URLs containing credentials. Provide per-account purge instructions, including exports and backups. Review Meta's current terms before distribution or enabling access for other users.

## 5. Storage contract

Use one DuckDB file per installation. All primary keys below begin with `account_id VARCHAR` (the app-scoped user ID). Add an explicit app namespace if the same installation ever uses multiple Meta apps. Use `VARCHAR` for IDs, `BIGINT` for counts, `TIMESTAMPTZ` for instants, and `UUID` for `run_id`. Set the session time zone to UTC. Track migration versions and apply each migration transactionally.

| Table | Key after account ID | Required payload and behavior |
|---|---|---|
| `posts` | `post_id` | `published_at`, `first_seen_at`, `last_seen_at`, `media_type`, `permalink`, `text` (nullable), `topic_tag`, `is_quote_post`, `has_replies`, `has_link`, `kind` (root/reply), nullable `parent_id`, `root_id`. Upsert metadata; preserve first seen. Store an explicit unknown value for an unrecognized or absent media type and retain the original type when provided. |
| `runs` | `run_id` | Immutable command, requested window, API version, field/metric sets, configuration fingerprint, start/end instants, status and counts. Status: running, complete, partial, failed or interrupted. |
| `checkpoints` | `run_id, stream` | Page progress and completion flag. Store only a safe opaque cursor if permitted; otherwise replay the bounded window. Maintain separate last-successful discovery boundaries for roots and replies. |
| `post_snapshots` | `post_id, run_id` | `observed_at`, nullable `target_at`, `source` (baseline/scheduled/manual), six nullable count columns named after the post metrics, per-metric status map, quality flags. One successful response per post/run, not one row per retry. Add a unique index on (account_id, post_id, target_at) for scheduled samples; a null target denotes an unscheduled observation. |
| `profile_points` | `metric, period, end_time` | Count, latest retrieval time and run ID. Upsert revised intervals, never add repeated fetches. |
| `account_totals` | `run_id, since_at, until_at, metric` | Count, status, `observed_at`. Different or overlapping ranges are not additive. |
| `link_clicks` | `run_id, since_at, until_at, link_key` | Click count and observation time. Never join to a post merely because URLs match. |
| `follower_snapshots` | `run_id` | `observed_at`, nullable `followers_count`, status. |
| `run_items` | `run_id, stream, item_key` | Work state, attempts, next eligible retry, safe error category, optional target instant. This is the durable work queue. |
| `post_labels` | `post_id, label_type, label_value` | User-supplied topic and format labels, provenance and update time. Never overwrite manual labels during collection. |

**Invariants:** Counts are nullable, not default zero. Enforce nonnegative present counts. A completed snapshot is immutable. Persist the snapshot and its work-item completion in the same transaction. Never hold a transaction open during HTTP calls. A missing post in one list response is not proof of deletion. Flag confirmed unavailability separately and stop polling unavailable objects. Respect deletion and retention requirements.

Use an OS-level lock for one writer. Reject a second run with a clear busy status. Make exports under the same coordination policy or query an offline copy. Keep logs separate: emit structured records with run ID, endpoint template, status, duration, retries, records received and written, and lag. Do not log request URLs, response bodies, text, handles or credential-bearing exception strings.

## 6. Collection algorithm

### Discovery and recovery

1. Resolve `/me`, verify the expected account, acquire the writer lock and create a durable run with a fixed upper bound. Resuming uses that run's original bounds and configuration. Reject mismatched account or configuration.
2. Scan each enabled stream independently. For incremental discovery, start two hours before the last successful boundary, bounded by the earliest supported date. Reconcile the previous seven days daily to catch late appearances or metadata edits. Both windows are configurable local defaults.
3. Use `after` only for forward paging. Keep the range and fields fixed. If a next link is present, extract only the continuation token, then rebuild the request against the trusted host. Do not forward headers to arbitrary URLs. If only an after cursor is returned, test the continuation behavior in the smoke test; support a final empty page. Never infer completion solely from a short page. Detect repeated cursors, no progress and a page cap. Mark ambiguous or truncated scans partial.
4. In one transaction per page, upsert valid rows, enqueue due items and checkpoint progress. Advance a discovery boundary only after successful exhaustion. On an expired cursor, restart the same window and deduplicate. An invalid record must be visible in the summary and cannot silently advance a completeness claim.
5. An explicit backfill queues one baseline per eligible post, including older posts. A repeated backfill with a new run ID means a deliberate refresh. Skip known repost facades. New posts get an initial sample as soon as discovered. Fetch account insights separately, including followers without a range. Account jobs need not run on every post poll.
6. On restart, safely requeue interrupted work, skip completed items and continue incomplete pages. A failed post does not block unrelated posts. A revoked token, account mismatch or global permission error stops the affected stream. Exit partial if any required work remains.

### Sampling and request budget

Run a short-lived `tick` every 15 minutes with macOS `launchd` or another external scheduler. The interval is a discovery cadence, not a request for every post on every tick. Use actual UTC instants; never depend on a process sleeping for days.

| Age since publication | Nominal observation targets |
|---|---|
| First 24 hours | Every 30 minutes, from +30 minutes through +24 hours inclusive |
| After 24 hours through day 7 | Every six hours, from +30 hours through +168 hours |
| After day 7 through day 30 | Daily, from +192 hours through +720 hours |
| Older than 30 days | No automatic polling; allow explicit refresh |

- Compute targets from publication, not the last request. Store the actual response time separately. A discovery sample may satisfy a due target if it falls within tolerance. Allow up to 20 minutes late for subdaily targets in the first day and one hour for later targets, except for the named KPI windows in §7, which take precedence. If several windows overlap, match the most recent due target and use the observation only once in storage. Skip redundant calls. After downtime, collect one current result, mark skipped targets as gaps and do not fabricate past samples. Never schedule a fresh baseline for an already imported post on every tick.
- Sample followers daily. Request a recent bounded account range daily and reconcile revised profile points. Preserve the exact request window for every total. Do not assume the current day is final.
- Estimate traffic before committing: the full schedule is 48 + 24 + 23 = 95 scheduled post reads per post, plus any separate baseline. At 10 posts/day in steady state, budget about 950 scheduled reads/day, plus discovery, baselines, account calls and retries. This is a planning estimate, not a provider quota.
- Meta's general API limits depend on the app/user pair and rolling usage. The publishing cap is unrelated. Use a configurable local request budget, count retries and pagination, prioritize due first-hour and 24-hour samples over old baselines, and defer safely when capped. Report deferred work and lag.
- Set explicit connect and read timeouts (suggested 5 and 20 seconds). Retry transient transport failures, throttling and retryable server errors with bounded exponential backoff and jitter, up to three retries after the first attempt. Honor `Retry-After`; if the wait exceeds the tick budget, persist the next eligible time and exit. Inspect API error envelopes, not just status codes. Never retry invalid input, denied permissions or expired tokens in a loop.

## 7. KPI definitions and analysis

Compute metrics in versioned SQL views or parameterized queries, not in the HTTP client. Evaluate one observation at a time. Keep counts as integers and rates as fractions; multiply by 100 only for presentation. Always publish the numerator, denominator, sample age and coverage with a rate.

| KPI | Rule |
|---|---|
| Engagements | Likes + replies + reposts + quotes, with all four present. Track shares separately to avoid uncertain overlap. Not a count of unique people. |
| Engagement rate | Engagements / views. Return null when views are missing or zero, or any component is missing. |
| Conversation rate | Replies / views, with the same denominator rule. |
| Amplification rate | (Reposts + quotes) / views. |
| First hour, 24 hours, seven days | Use the first observation **at or after** the target, within +20 minutes, +30 minutes and +6 hours respectively. Record the actual age. Outside tolerance, mark missing. |
| Velocity | Difference between consecutive valid counts divided by actual elapsed hours. Exclude duplicate times, gaps exceeding twice the scheduled interval and counter decreases. Flag decreases; never silently clamp. |
| Peak velocity | Highest eligible interval rate and its start/end times. Report the interval, not an exact peak minute. Compare like sampling widths. |
| Follower growth | Difference between comparable account observations. Report elapsed time; do not assign gains to one post. |

**Comparison policy:** Default to root posts, excluding repost facades. Analyze authored replies separately. An authored thread length is the root plus owned continuations with a verified root ID, not the API's reply count. If own-reply coverage is incomplete, mark length unknown. Do not add engagement across a root and its children.

Compare by topic, format (including manually tagged infographics), local posting hour, weekday, thread length and number of root posts in the preceding 24 hours. Require adequate discovery history for frequency. For each cohort, show eligible posts, observed posts, coverage, median views, median engagement rate and pooled engagements / pooled views, using only rows with valid denominators for the pooled rate. Flag fewer than ten measured posts as exploratory. Keep missing ages out of rankings. Treat associations as descriptive, not causal.

### Reference query: 24-hour comparison

Implement this as a parameterized query. Bind the account ID and an as-of UTC instant. Only include posts old enough for the full eligibility window. The left join keeps missing observations visible. Bind the as-of parameter as a timezone-aware timestamp. A null engagement rate must not remove a post with valid views.

```sql
WITH eligible AS (
    SELECT account_id, post_id, published_at
    FROM posts
    WHERE account_id = ? AND kind = 'root'
      AND media_type <> 'REPOST_FACADE'
      AND published_at + INTERVAL '24 hours 30 minutes' <= ?
),
ranked AS (
    SELECT p.account_id, p.post_id, s.observed_at, s.views,
           s.likes + s.replies + s.reposts + s.quotes AS engagements,
           ROW_NUMBER() OVER (
               PARTITION BY p.account_id, p.post_id
               ORDER BY s.observed_at, s.run_id
           ) AS rn
    FROM eligible p
    JOIN post_snapshots s USING (account_id, post_id)
    WHERE s.observed_at BETWEEN p.published_at + INTERVAL '24 hours'
                            AND p.published_at + INTERVAL '24 hours 30 minutes'
)
SELECT p.post_id, p.published_at, r.observed_at,
       r.observed_at - p.published_at AS observed_age,
       r.views, r.engagements,
       r.engagements::DOUBLE / NULLIF(r.views, 0) AS engagement_rate,
       r.observed_at IS NOT NULL AS sampled
FROM eligible p
LEFT JOIN ranked r
  ON r.account_id = p.account_id AND r.post_id = p.post_id AND r.rn = 1
ORDER BY r.views DESC NULLS LAST, p.post_id;
```

For the first sample in the window, return the values as measured, even if a later sample is more complete. Test a post with 1,000 views, 40 likes, 5 replies, 3 reposts and 2 quotes: 50 engagements, 5% engagement, 0.5% conversation and 0.5% amplification. For another post with only a day-three baseline, the 24-hour result must be missing.

## 8. Delivery milestones

| Milestone | Implementation | Acceptance gate |
|---|---|---|
| 1. Offline vertical slice | Scaffold package, mock transport, typed post model, pagination, lifetime parser, first schema migration and an import command. | Synthetic two-page import yields two unique posts and two snapshots. Replaying the run ID writes no duplicates. Another run ID adds two observations. |
| 2. Complete the client | Add account metric shapes, follower reads, optional owned replies, typed errors, bounded retries, auth providers and redaction. | Mock tests verify paths, query parameters, scopes documented for each feature, no range on followers and no secrets in captured output. |
| 3. Make collection durable | Add run queue, checkpoints, account isolation, reconciliation, writer lock, resume and status commands. | Kill after the first committed page and after a successful HTTP call but before commit. Resumption matches uninterrupted row counts. No partial scan advances a watermark. |
| 4. Schedule and analyze | Add the age-based planner, stale-target handling, SQL views, optional labels, Parquet export and coverage summaries. | Simulate 31 days with a fake clock. Verify 95 scheduled targets, no duplicate boundary samples, correct handling of sleep, and all KPI fixtures. |
| 5. Validate and package | Document setup and renewal, build a wheel, add a sample scheduler config, run a human-approved smoke test and prepare release notes. | Clean installation works with and without collector dependencies. Offline gates pass; record live verification separately. Do not publish automatically. |

### First test fixture: no token or network required

Use a fake clock at `2026-12-25T18:00:00Z`. Use a mock transport and a temporary database; supply a fictional token via the test provider. The fixture is intentionally minimal. Use page size 1 and request only `likes,replies` in this test.

```json
{
  "me": {"id": "100", "username": "example_author"},
  "page_1": {
    "data": [{"id": "201", "timestamp": "2026-12-25T17:00:00+0000", "media_type": "TEXT_POST"}],
    "paging": {"cursors": {"after": "page-two"}}
  },
  "page_2": {
    "data": [{"id": "202", "timestamp": "2026-12-24T17:00:00+0000", "media_type": "IMAGE"}]
  },
  "insights_201": {
    "data": [
      {"name": "likes", "period": "lifetime", "values": [{"value": 4}]},
      {"name": "replies", "period": "lifetime", "values": [{"value": 0}]}
    ]
  },
  "insights_202": {
    "data": [{"name": "likes", "period": "lifetime", "values": [{"value": 7}]}]
  }
}
```

Assert that the second page request uses `after=page-two`. For ID 201, replies must be zero with status `ok`. For ID 202, replies must be null with status `missing`. Both observations must carry the fake response time, not the publication time. Re-execute the collector service with the original run ID and verify there are still two posts and two snapshots. Advance the clock by 24 hours and repeat the explicit baseline import under a new run ID: expect two posts and four snapshots. This fixture tests ingestion, not the schedule.

### CLI contract

Use these as target commands, not commands to run before implementation. Default to a private local database. Use a stable run ID in summaries. For each command, avoid writing or exporting data from a different account than the configured account. Never print tokens, post text or link URLs in status output.

```bash
uv sync --extra collector --group dev
uv run threads-analytics doctor
uv run threads-analytics backfill --days 90
uv run threads-analytics tick --dry-run
uv run threads-analytics tick
uv run threads-analytics status
uv run threads-analytics resume --run-id "$RUN_ID"
uv run threads-analytics export --age 24h --output ./posts-24h.parquet
```

- `doctor` checks configuration, account identity, effective read access, database availability and known expiry. Report unknown expiry as unknown. Avoid writes to account data.
- `backfill` accepts a day count or explicit bounds, not both. `tick` discovers posts and processes due work, including deferred items. Dry run reads local state only and estimates requests without network calls or mutations. `resume` reuses the original run ID and never replays completed work.
- `status` shows last successful discovery, oldest pending sample, gaps, next eligible retry and counts by outcome. `export` produces a typed Parquet file with account, as-of time, ages, counts, rates, coverage and query version. Omit text by default. Write atomically; require an explicit overwrite flag.
- Exit codes: 0 complete, 2 invalid input, 3 authentication or permission failure, 4 partial or deferred work, 5 unexpected failure, 6 busy writer. Support a machine-readable JSON summary on stdout; diagnostics go to stderr.

## 9. Verification and release checklist

### Offline tests

- [ ] Simulate pages with duplicate IDs, identical timestamps, empty final page, a repeated cursor, a rejected cursor, a malicious next URL and a network failure on page two. Ensure no cross-host requests and no false completion.
- [ ] Cover absent text, omitted permalinks, unknown types, quotes, repost facades, carousel roots, missing metrics and actual zeros. Include a 19-digit ID and a timestamp with a non-UTC offset.
- [ ] Test a root and two owned continuations under the same root, plus an owned reply to somebody else's post. Count only the first three in the authored thread. With incomplete reply coverage, return unknown rather than one.
- [ ] Test a 429 with a long retry delay, a timeout followed by success, exhausted retries, revoked permissions and an error envelope returned with a successful HTTP status. Verify every retry counts toward the budget.
- [ ] Confirm that a token, code, secret and test post text never appear in logs, exceptions, run records or default exports. Verify isolation when switching accounts on the same machine.
- [ ] Check the 24-hour query with samples at 23:59, 24:00, 24:30 and 24:31 after publication. Test a zero denominator, a missing metric, a declining count, a gap and a repeated measurement. Test both daylight-saving transitions in the display zone.
- [ ] Test account data with non-midnight interval ends, overlapping range totals, duplicate points, corrections, clicks with sensitive query strings and followers fetched without a date range.
- [ ] Verify schema upgrade on a prior database, rollback on failure, a competing writer, a crash during export and repeated resume calls. Run the same fixtures with the HTTP-only package.

### Quality gates and live check

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run pytest -m "not live" -q
uv build
```

Use CI for the minimum supported Python version and the latest version supported by all dependencies. Run on Linux and macOS. Block real network calls in offline tests. Gate release on the behavioral cases above, not just a coverage percentage.

**Optional live smoke test, run only by the account owner or with explicit authorization:** Use a new temporary database, a read-only user token, a bounded recent window and a maximum of ten network requests including retries. Identify the account, fetch up to two small pages of authored posts, read one eligible post's insights, then fetch a short account range and the current follower count. Verify the ID, timestamp, units and response shapes. Compare one post to the Threads interface at roughly the same time; document any discrepancy without assuming instant consistency. If no eligible post exists or a feature is unavailable, mark that check unverified. Do not emit raw responses. Remove the temporary data afterward.

**Release record:** List tested API host/version, permissions, observed fields, unavailable metrics, test results, migration version and known limitations. Record any unverified live checks. Include a troubleshooting guide for token expiration, missing scopes, stale data, system sleep, throttling and database locks.

**Later, only if justified by usage:** Add a secure OAuth service for multiple users, an async client for larger workloads, or a dashboard on top of the exported dataset. Do not require any of these to finish the personal collector.

## 10. Primary references

Use these sources to recheck the contract before implementation and when upgrading API versions. Sampling frequencies, thresholds, package names, table design and KPI definitions are project choices, not Meta requirements.

- [Meta: Threads Insights API](https://developers.facebook.com/documentation/threads/insights) — scopes, metric types, reply semantics, time bounds and example responses.
- [Meta: User endpoint reference](https://developers.facebook.com/documentation/threads/reference/user) — list limits, date bounds and cursors.
- [Meta: Retrieve posts](https://developers.facebook.com/documentation/threads/retrieve-and-discover-posts/retrieve-posts) and [retrieve user replies](https://developers.facebook.com/documentation/threads/retrieve-and-manage-replies/retrieve-replies) — fields and ownership.
- [Meta: Reply permissions](https://developers.facebook.com/documentation/threads/retrieve-and-manage-replies) — optional reply-reading scope.
- [Meta: Create a Threads app](https://developers.facebook.com/documentation/threads/get-started/create-an-app), [get access tokens](https://developers.facebook.com/documentation/threads/get-started/get-access-tokens-and-permissions) and [long-lived tokens](https://developers.facebook.com/documentation/threads/get-started/long-lived-tokens) — setup, consent and renewal.
- [Meta: Threads overview](https://developers.facebook.com/documentation/threads/overview) — hosts and rate limits.
- [Meta's Threads API collection on Postman](https://www.postman.com/meta/threads/collection/dht3nzz/threads-api) — supplementary request examples.

**Agent handoff:** Start with milestone 1. Report the working offline import command, the two-run row counts, tests and any deviations from this plan. Do not wait for credentials to begin.

