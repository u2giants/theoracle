"""Batch order for transcript processing stages."""

from typing import Literal


def pending_order(column: Literal["clean_tried_at", "private_tried_at", "summarized_at"]) -> str:
    """Give new calls and oldest retries half a batch each, then fill unused slots."""
    order = f"{column} NULLS FIRST, meeting_at DESC NULLS LAST, id"
    return (
        f"ORDER BY (row_number() OVER (PARTITION BY {column} IS NULL ORDER BY {order}) "
        f"> %s), {order} LIMIT %s"
    )
