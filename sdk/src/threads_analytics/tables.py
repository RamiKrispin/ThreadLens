"""Results as flat rows, and as a pandas table when pandas is installed."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from .errors import InvalidInputError
from .models import Row

if TYPE_CHECKING:
    import pandas as pd


@runtime_checkable
class HasRows(Protocol):
    def to_rows(self) -> list[Row]: ...


def _columns(dtype: str, names: str) -> dict[str, str]:
    return dict.fromkeys(names.split(), dtype)


# Fixed types, so that a column keeps its type when all of its values are missing.
COLUMN_TYPES = {
    **_columns(
        "string",
        """account_id post_id thread_id root_id replied_to_id username name biography media_type
        permalink shortcode text topic_tag link_attachment_url error message url breakdown
        group_code group_name kpi metric label status likes_from decreased views_status
        likes_status replies_status reposts_status quotes_status shares_status clicks_status
        followers_status""",
    ),
    **_columns(
        "Int64",
        """views likes replies reposts quotes shares clicks followers part parts posts
        engagements posts_measured current previous change views_gained engagements_gained
        followers_gained followers_change""",
    ),
    **_columns(
        "Float64",
        """share share_of_first age_hours engagement_rate conversation_rate amplification_rate
        typical times_typical change_rate average_7_days hours views_per_hour
        engagements_per_hour share_before share_now share_change likes_per_1000_views
        replies_per_1000_views reposts_per_1000_views quotes_per_1000_views
        clicks_per_1000_views""",
    ),
    **_columns("boolean", "is_verified is_quote_post has_replies likes_reliable attempted"),
    **_columns(
        "datetime64[ns, UTC]",
        """published_at observed_at since until end_time current_since current_until
        previous_since previous_until observed_from observed_to""",
    ),
    **_columns("datetime64[ns]", "pacific_date week_start"),
}


def to_rows(results: HasRows | Iterable[HasRows]) -> list[Row]:
    """The rows of one result or of several, such as all posts."""
    if isinstance(results, HasRows):
        return results.to_rows()
    return [row for result in results for row in result.to_rows()]


def to_dataframe(results: HasRows | Iterable[HasRows] | list[Row]) -> pd.DataFrame:
    """A pandas table with typed columns. A missing value is `<NA>`, never 0.

    Takes one result, several results, or rows from methods such as `daily_rows()`.
    Needs pandas: `pip install "threads-analytics[pandas]"`.
    """
    try:
        import pandas as pd
    except ImportError:
        pd = None  # type: ignore[assignment]
    if pd is None:
        raise ImportError('pandas is not installed. Run: pip install "threads-analytics[pandas]"')
    rows: list[Row] = []
    for result in [results] if isinstance(results, HasRows) else results:
        rows.extend([result] if isinstance(result, dict) else result.to_rows())
    names = list(dict.fromkeys(name for row in rows for name in row))
    unknown = [name for name in names if name not in COLUMN_TYPES]
    if unknown:
        raise InvalidInputError(f"Unknown columns: {', '.join(unknown)}.")
    return pd.DataFrame(
        {
            name: pd.Series([row.get(name) for row in rows], dtype="object").astype(
                COLUMN_TYPES[name]  # type: ignore[call-overload]
            )
            for name in names
        }
    )
