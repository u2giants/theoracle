"""Parse stored report headings."""

from __future__ import annotations


def _split_report_md(report_md: str) -> tuple[str, str]:
    """Recover ``(title, summary)`` from the Markdown ``_report_md`` renders."""
    head = str(report_md).split("\n## Findings", 1)[0]
    title, _, summary = head.partition("\n\n")
    if title.startswith("# "):
        title = title[2:]
    return title.strip(), summary.strip()
