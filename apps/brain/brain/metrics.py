"""Operational numbers: the store and its first feed (#520 J1).

A number here is counted from recorded events or loaded from an admin's file.
No model ever writes one. Each metric says what it counts, from where and what
it leaves out, because a number without its definition misleads.

First feed: days from order entry to invoice, by month, counted from the order
events already in ``cmap.process_event``. Three limits shape it:

* The order feed has no ship date. The invoice date stands in for it, and the
  company invoices after proof of delivery, so the goods left earlier.
* Order history starts on one day. A month soon after that day can only contain
  orders that moved fast, so its median looks far too good. A month counts only
  when ``MIN_HISTORY_DAYS`` of history lie before it.
* Late shipments are not measured: the feed carries no date the customer asked
  for, so nothing says which shipment was late.
"""

from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from brain.db import get_pool

ORDER_TO_INVOICE = "order_to_invoice_days"
MIN_HISTORY_DAYS = 180
MIN_ORDERS = 20
MAX_UPLOAD_ROWS = 5000

ORDER_TO_INVOICE_DEFINITION = (
    "Median days from the day an order line was entered to its invoice date, "
    "grouped by the month of the invoice. The invoice date stands in for the ship "
    "date, and invoices follow proof of delivery, so goods left earlier. Lines with "
    "several invoices, lines not invoiced yet and lines invoiced before they were "
    f"entered are left out. A month needs {MIN_ORDERS} lines and {MIN_HISTORY_DAYS} "
    "days of order history before it."
)


@dataclass
class MetricSpec:
    key: str
    name: str
    unit: str
    definition: str
    source_system: str
    function_key: str | None = None
    better: str | None = None


def save_metric(conn: Any, spec: MetricSpec) -> str:
    """Create or update one metric's description; return its id. No commit."""
    row = conn.execute(
        "INSERT INTO cmap.metric_def (key, name, unit, definition, source_system, better, "
        "function_id, entity_id) VALUES (%(key)s, %(name)s, %(unit)s, %(definition)s, "
        "%(source_system)s, %(better)s, "
        "(SELECT id FROM cmap.function WHERE key = %(function_key)s), "
        "(SELECT id FROM cmap.entity WHERE entity_type = 'Metric' "
        " AND lower(canonical_name) = lower(%(name)s) ORDER BY id LIMIT 1)) "
        "ON CONFLICT (key) DO UPDATE SET name = EXCLUDED.name, unit = EXCLUDED.unit, "
        "definition = EXCLUDED.definition, source_system = EXCLUDED.source_system, "
        "better = EXCLUDED.better, function_id = EXCLUDED.function_id, "
        "entity_id = EXCLUDED.entity_id, invalidated_at = NULL, updated_at = now() "
        "RETURNING id::text",
        spec.__dict__,
    ).fetchone()
    return str(row[0])


# One order line's entry and invoice; the event's own subject is the line.
_LINE_TIMES_SQL = """
SELECT o.object_key,
       min(e.occurred_at) FILTER (WHERE e.activity = 'Sales order line entered') AS entered,
       max(e.occurred_at) FILTER (WHERE e.activity = 'Shipped to customer') AS invoiced
FROM cmap.process_event e
JOIN cmap.process_event_object o ON o.event_id = e.id
 AND o.object_type = 'order_line' AND o.qualifier = 'subject'
WHERE e.origin = 'order_history' AND e.retracted_at IS NULL
  AND e.activity IN ('Sales order line entered', 'Shipped to customer')
GROUP BY o.scope_key, o.object_key
"""


def refresh_order_to_invoice(now: datetime | None = None) -> dict[str, int]:
    """Recount every month from the recorded order events."""
    now = now or datetime.now(UTC)
    with get_pool().connection() as conn:
        rows = conn.execute(
            f"""
WITH line AS ({_LINE_TIMES_SQL}),
     history AS (SELECT min(entered) AS starts FROM line)
SELECT date_trunc('month', invoiced AT TIME ZONE 'UTC')::date AS period,
       percentile_cont(0.5) WITHIN GROUP (
         ORDER BY extract(epoch FROM invoiced - entered) / 86400.0),
       count(*)
FROM line, history
WHERE entered IS NOT NULL AND invoiced >= entered
  AND date_trunc('month', invoiced AT TIME ZONE 'UTC')
      >= (history.starts AT TIME ZONE 'UTC') + make_interval(days => %(history)s)
  AND date_trunc('month', invoiced AT TIME ZONE 'UTC')
      < date_trunc('month', %(now)s::timestamptz AT TIME ZONE 'UTC')
GROUP BY 1 HAVING count(*) >= %(least)s ORDER BY 1
""",
            {"history": MIN_HISTORY_DAYS, "now": now, "least": MIN_ORDERS},
        ).fetchall()
        metric_id = save_metric(
            conn,
            MetricSpec(
                key=ORDER_TO_INVOICE,
                name="Order entry to invoice",
                unit="days",
                definition=ORDER_TO_INVOICE_DEFINITION,
                source_system="ColdLion order history",
                function_key="logistics-shipping",
                better="lower",
            ),
        )
        # Counted, not collected: a month that no longer qualifies disappears.
        conn.execute("DELETE FROM cmap.metric_value WHERE metric_id = %s", (metric_id,))
        for period, value, lines in rows:
            conn.execute(
                "INSERT INTO cmap.metric_value (metric_id, period, value, sample_size) "
                "VALUES (%s, %s, %s, %s)",
                (metric_id, period, round(float(value), 1), lines),
            )
        conn.commit()
    return {"months": len(rows), "lines": sum(int(r[2]) for r in rows)}


# ----------------------------------------------------------------- upload


class BadRows(ValueError):
    """The file was refused; ``problems`` names every bad row."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems[:5]))
        self.problems = problems


def _month(text: str) -> date | None:
    match = re.fullmatch(r"(\d{4})-(\d{2})(?:-(\d{2}))?", text)
    if match is None:
        return None
    try:
        return date(int(match[1]), int(match[2]), int(match[3] or 1)).replace(day=1)
    except ValueError:
        return None


def _number(text: str) -> float | None:
    if not re.fullmatch(r"-?(\d+|\d{1,3}(,\d{3})+)(\.\d+)?", text):
        return None
    value = float(text.replace(",", ""))
    return value if math.isfinite(value) else None


def parse_rows(text: str, period_column: str, value_column: str) -> list[tuple[date, float]]:
    """Read month and number from a CSV; refuse the whole file on any bad row."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    columns = reader.fieldnames or []
    missing = [c for c in (period_column, value_column) if c not in columns]
    if missing:
        raise BadRows([f"the file has no column named {c!r}" for c in missing])
    twice = sorted({c for c in columns if columns.count(c) > 1})
    if twice:
        raise BadRows([f"the file has two columns named {c!r}" for c in twice])
    out: dict[date, float] = {}
    problems: list[str] = []
    for n, row in enumerate(reader, start=2):
        if n > MAX_UPLOAD_ROWS + 1:
            raise BadRows([f"the file has more than {MAX_UPLOAD_ROWS} rows"])
        if None in row:
            # Usually 1,014 without quotes, which would be read as 1.
            problems.append(
                f"row {n}: more values than columns (put quotes around a number with a comma)"
            )
            continue
        raw_period = (row[period_column] or "").strip()
        raw_value = (row[value_column] or "").strip()
        period, value = _month(raw_period), _number(raw_value)
        if period is None:
            problems.append(f"row {n}: {raw_period[:40]!r} is not a month (use 2026-11)")
        if value is None:
            problems.append(f"row {n}: {raw_value[:40]!r} is not a number")
        if period is not None and period in out:
            problems.append(f"row {n}: month {period:%Y-%m} appears twice")
        if period is not None and value is not None:
            out.setdefault(period, value)
    if not out and not problems:
        problems.append("the file has no rows")
    if problems:
        raise BadRows(problems)
    return sorted(out.items())


def load_upload(
    spec: MetricSpec, text: str, period_column: str, value_column: str, employee_id: str
) -> int:
    """Store an admin's monthly numbers; a month already stored is corrected."""
    if spec.key == ORDER_TO_INVOICE:
        raise BadRows([f"{spec.key} is counted by Oracle and cannot be uploaded"])
    rows = parse_rows(text, period_column, value_column)
    with get_pool().connection() as conn:
        stored = conn.execute(
            "SELECT unit, definition, source_system FROM cmap.metric_def d WHERE key = %s "
            "AND EXISTS (SELECT 1 FROM cmap.metric_value v WHERE v.metric_id = d.id)",
            (spec.key,),
        ).fetchone()
        if stored is not None:
            # New words on old numbers would change what the old numbers say.
            changed = [
                f"{spec.key} already holds numbers with another {label}: {old!r}. "
                "Keep it the same, or load this file under another name"
                for label, old, new in (
                    ("unit", stored[0], spec.unit),
                    ("definition", stored[1], spec.definition),
                    ("source system", stored[2], spec.source_system),
                )
                if old != new
            ]
            if changed:
                raise BadRows(changed)
        metric_id = save_metric(conn, spec)
        for period, value in rows:
            conn.execute(
                "INSERT INTO cmap.metric_value (metric_id, period, value, loaded_by) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (metric_id, period, dims) DO UPDATE SET "
                "value = EXCLUDED.value, loaded_by = EXCLUDED.loaded_by, loaded_at = now()",
                (metric_id, period, value, employee_id),
            )
        conn.commit()
    return len(rows)


# ------------------------------------------------------------------- read


def load_metrics(conn: Any, function_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Every current metric that has numbers, oldest month first."""
    rows = conn.execute(
        "SELECT d.id::text, d.key, d.name, d.unit, d.definition, d.source_system, d.better, "
        "d.function_id::text, f.name, d.entity_id::text, "
        "jsonb_agg(jsonb_build_object('period', to_char(v.period, 'YYYY-MM'), "
        "'value', v.value, 'sample_size', v.sample_size, 'dims', v.dims) "
        "ORDER BY v.period, v.dims), max(v.loaded_at) "
        "FROM cmap.metric_def d JOIN cmap.metric_value v ON v.metric_id = d.id "
        "LEFT JOIN cmap.function f ON f.id = d.function_id "
        "WHERE d.invalidated_at IS NULL "
        "AND (%(ids)s::uuid[] IS NULL OR d.function_id = ANY(%(ids)s::uuid[])) "
        "GROUP BY d.id, f.name ORDER BY d.name",
        {"ids": function_ids},
    ).fetchall()
    keys = (
        "id", "key", "name", "unit", "definition", "source_system", "better",
        "function_id", "function", "entity_id", "values",
    )
    return [
        {**dict(zip(keys, row[:11], strict=True)), "loaded_at": row[11].isoformat()}
        for row in rows
    ]


def monthly(metric: dict[str, Any]) -> list[tuple[str, float]]:
    """The metric's own months, oldest first; rows split by a dimension are parts."""
    return [(v["period"], float(v["value"])) for v in metric["values"] if not v["dims"]]


def month_name(period: str) -> str:
    return f"{date.fromisoformat(period + '-01'):%b %Y}"


def plain(value: float) -> str:
    return f"{value:,.1f}".removesuffix(".0")


def recent_change(metric: dict[str, Any]) -> tuple[float, float] | None:
    """The newest month and the average of the three before it."""
    values = [v for _period, v in monthly(metric)]
    if len(values) < 2:
        return None
    before = values[-4:-1]
    return values[-1], sum(before) / len(before)


def describe(metric: dict[str, Any]) -> str:
    """The newest number with its month and system, and how it compares."""
    period, value = monthly(metric)[-1]
    said = (
        f"{metric['name']} was {plain(value)} {metric['unit']} in {month_name(period)} "
        f"according to {metric['source_system']}."
    )
    change = recent_change(metric)
    if change is None:
        return said
    return f"{said} The months just before averaged {plain(change[1])}."


__all__ = [
    "BadRows", "MetricSpec", "describe", "load_metrics", "load_upload", "month_name",
    "monthly", "parse_rows", "plain", "recent_change", "refresh_order_to_invoice",
    "save_metric",
]
