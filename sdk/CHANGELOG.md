# Changelog

Until 1.0, a new minor version (0.2.0) may change how the SDK is used. A patch version (0.1.1) only fixes problems.

## 0.1.0 (not released yet)

The first version. It reads your own Threads account and never publishes, changes or deletes anything.

- **Account and posts:** your profile, posts, replies and multi-part threads.
- **Stats:** stats of one or many posts, account views by day, engagement totals, clicks per link, followers and demographics.
- **KPIs:** rates, comparison with your usual post, period comparison, and growth between readings you saved.
- **Tables:** flat rows, or pandas tables with the `pandas` extra.
- **Token:** its permissions and end date, renewal, and `threads-analytics doctor` to find setup problems.

Known limits:

- Threads returns far too few likes for single posts, so engagements leave them out.
- Token renewal and growth were tested on simulated data only, not on a real account.
- Windows is not tested.
