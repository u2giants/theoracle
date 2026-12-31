"""Why samples are late: the step that used up the time, and the pattern (#2197).

Albert, 2026-12-24 (Q79): a late sample means a step of the process failed, and
the Oracle says which one: the factory, the licensor's approval, or our files.

DesignFlow records when a design was submitted and approved and when the sample
photos came; its stage lists say how many days each step may take. It does not
record when the factory got our files. The factory mail does, so one bounded
model call per item reads it. Every date must be shown by words that are in the
mail, or it is dropped. Where mail gives no date, the day staff asked for the sample,
typed on the Master Data sheet, stands in: the request goes out with the files (same
day for 267 of 367 samples with both dates, within a week for 349). It never replaces
a mailed date. Code, not the model, then names the step. When the dates cannot tell
our files from the factory, the cause is "not known".

A pattern counts batches, not items: items of one licensor approved and
photographed on the same days were one job.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import statistics
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Json

from brain.config import Settings, get_settings
from brain.db import NETWORK_LIMITS, get_pool
from brain.extract.designflow_licensing import parse_event_date
from brain.llm import message_content, parse_json_reply
from brain.seats import stage_model
from brain.stage_chat import stage_chat
from brain.visibility import source_visible_sql

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "late_sample.md"
SEAT = "flat"
WINDOW_DAYS = 365
MAX_READS = 100  # a run; the first year of samples is caught up over a few days
RUN_SECONDS = 240.0
WORKERS = 4
MAX_LINES = 150
MAX_LINE_CHARS = 600
MAX_PASSAGES = 6
MAX_PASSAGE_CHARS = 1500
# Days we may take to send our files once the design is approved. DesignFlow plans none.
# Agreed for now (#2197): up to 4 days is shown and not called late, more is late, because
# the owner asked for this cause by name. One number to change when he rules on it.
# Staff's normal time (December 28, 2026) is two working days, but only when a factory is
# already chosen and no RFQ line has to be made. No record read here shows either (of 586
# samples none links to an RFQ line and 2 name a chosen factory), so that rule judges no
# sample. Four calendar days are never stricter than it: a weekend stretches two to four.
FILES_ALLOWED_DAYS = 4
# Our assumption until staff confirm it (#2197): past this many days with no customer's
# order in sight, the item was probably waiting for one, so the cause is not known.
FILES_UNEXPLAINED_DAYS = 30
UNEXPLAINED_WAIT = "files_wait_unexplained"
MIN_BATCHES = 5  # fewer says nothing about how a step usually runs
# Who gets these counts in a chat answer: "everyone", "totals" (everyone the totals,
# admins also factory, licensor and product type) or "admins". Every active employee,
# and nobody else: owner ruling 2026-12-30 (Q169 A, #2197).
CHAT_AUDIENCE = "everyone"

SUBMITTED = ("Concept Submitted", "Concept Resubmitted")
APPROVED = ("Concept Approved", "Concept approved with Changes")
REFUSED = ("Concept Needs Revisions", "Concept Not Approved at All")
PHOTOS = "Pre-pro Photos Received"

# (list key, stage name) on DesignFlow's stage lists.
REVIEW = ("licensing", "Submission")
RE_REVIEW = ("licensing", "Re-Submission (1 Time)")
SAMPLING = ("sampling", "Sample Started")

# The licensor as DesignFlow's licensing records spell it -> its stage list name.
# DC, Harry Potter and Friends use Warner's days and Paw Patrol Nickelodeon's:
# owner ruling 2026-10-18, designflow-tracking helpers/stageCatalogScope.js.
LICENSOR_SCOPE = {
    "DISNEY": "Disney", "STAR WARS": "LucasFilm, LLC (Star Wars)", "MARVEL": "Marvel",
    "WARNER BROS": "Warner Brothers", "DC": "Warner Brothers",
    "HARRY POTTER": "Warner Brothers", "FRIENDS TV": "Warner Brothers",
    "VIACOM MULTI": "Nickelodeon (Paramount)", "PAW PATROL": "Nickelodeon (Paramount)",
    "NBC": "NBC Universal", "PEANUTS WORLDWIDE": "Peanuts", "SEGA": "SEGA",
    "STRAWBERRY SHORTCAKE": "Strawberry Shortcake (Wildbrain CPLP)", "WWE": "WWE",
    "TOEI - ONE PIECE": "One Piece (Toei)", "COCA COLA": "Coca-Cola",
    "SESAME STREET": "Sesame Street",
}
REASONS = {
    "no_factory_chosen": "no factory was chosen yet",
    "files_incomplete": "the files were incomplete",
    "design_changed": "the design changed",
    "failed_quality_check": "the sample failed a quality check",
    "material_not_ready": "material was not ready",
    "factory_busy": "the factory was busy",
    "factory_closed": "the factory was closed",
    "longer_time_promised": "the factory promised a longer time",
    "waiting_for_our_answer": "the factory waited for our answer",
}

RECORDS_SQL = """
SELECT l.itemheader_id_fk, l.status, l."date", btrim(coalesce(l."from", ''))
FROM dflow_prod."licensingStatus" l
WHERE l.itemheader_id_fk IS NOT NULL AND l.status = ANY(%s)
  AND l.package IS NOT TRUE
ORDER BY l.itemheader_id_fk, l.id
"""
ITEMS_SQL = """
SELECT i.item_id_pk, upper(btrim(i.item_num_id)), btrim(coalesce(i.item_descr_name, '')),
  concat_ws(' | ', type."mgCategory", type.mg_desc, sub.mg_desc), i.lic_vendor_sent_date
FROM dflow_prod."itemHeader" i
LEFT JOIN dflow_prod."merchGroup" type ON type.mg_id = i.udf_merchgroup01_id
LEFT JOIN dflow_prod."merchGroup" sub ON sub.mg_id = i.udf_merchgroup02_id
WHERE i.item_id_pk = ANY(%s) AND nullif(btrim(i.item_num_id), '') IS NOT NULL
"""
# The factory on the item's production POs, when they all name the same one.
FACTORIES_SQL = """
SELECT upper(btrim(d."itemNo")), min(btrim(v."vendorDesc"))
FROM dflow_prod."ProdOrderDetail" d
JOIN dflow_prod."ProdOrderHeader" h ON h."prodOrderNo"::text = d."prodOrderNo"::text
JOIN dflow_prod."externalVendor" v ON btrim(v."vendorCode") = btrim(h."vendorCode")
WHERE upper(btrim(d."itemNo")) = ANY(%s) AND nullif(btrim(v."vendorDesc"), '') IS NOT NULL
GROUP BY 1 HAVING count(DISTINCT btrim(v."vendorDesc")) = 1
"""
# The customer's order, for the item itself or for a pre-pack that holds it.
# A production PO is our own step, so it excuses no wait.
ORDERS_SQL = """
SELECT sku, min(created_time)::date FROM (
  SELECT upper(btrim(master_item_no)) AS sku, created_time
  FROM coldlion.order_history_line WHERE upper(btrim(master_item_no)) = ANY(%(skus)s)
  UNION ALL
  SELECT upper(btrim(c.sub_item_no)), l.created_time
  FROM coldlion.order_history_component c
  JOIN coldlion.order_history_line l ON l.id = c.line_id
  WHERE upper(btrim(c.sub_item_no)) = ANY(%(skus)s)
) o WHERE created_time IS NOT NULL GROUP BY sku
"""
# The day staff asked the factory for the sample, typed by hand on the Master Data sheet.
REQUESTS_SQL = """
SELECT upper(btrim(sku)), row_data->>'request_pre_production_sample'
FROM public.style_tracker_rows
WHERE upper(btrim(sku)) = ANY(%s)
  AND nullif(btrim(row_data->>'request_pre_production_sample'), '') IS NOT NULL
"""
STAGE_DAYS_SQL = """
SELECT l.key, s.name, d.scope_value, d.duration
FROM plm.stage_duration d JOIN plm.stage s ON s.id = d.stage_id
JOIN plm.stage_list l ON l.id = s.list_id
WHERE s.active AND d.duration IS NOT NULL AND l.key IN ('licensing', 'sampling')
"""

# Factory threads carry the order's D number or say "sample".
THREAD_TITLE = "(D[0-9]{4}|SAMPL)"
# "3.17.2026 Name: ..." on one line of a thread's running list.
LINE_SQL = (
    r"((?:[01]?\d)[./-](?:[0-3]?\d)[./-](?:20)?\d\d\s+[A-Z][a-z]+ ?[A-Za-z]*\s*[:：][^\n]{5,})"
)

StageDays = dict[tuple[str, str], dict[str, float]]

SKU_RE = re.compile(r"\b(?=[A-Z0-9]*[A-Z]{2})[A-Z0-9]{8,9}\d{2}\b")
DATE_RE = re.compile(
    r"(?<!\d)(?:(20\d\d)[./-](\d{1,2})[./-](\d{1,2})"
    r"|(\d{1,2})[./-](\d{1,2})[./-]((?:20)?\d\d))(?!\d)"
)
SHORT_DATE_RE = re.compile(r"(?<![\d./-])(\d{1,2})/(\d{1,2})(?![\d./-]*\d)")
# "Here are all the files, only AAA is still pending" is about every other item.
LEFT_OUT_RE = re.compile(r"pending|except|not (yet )?(included|approved)|missing", re.I)


class LateSampleError(RuntimeError):
    """Raised when DesignFlow or the model reply cannot be used."""


@dataclass
class Sample:
    """One item from first submission to its first sample photos."""

    item_id: int
    sku: str
    description: str
    licensor: str
    submitted: date
    approved: date
    photos: date
    reviews: list[tuple[date, date]]  # each time the licensor had it
    revisions: list[tuple[date, date]]  # each time we had it back for changes
    submissions: int
    ordered: date | None = None
    merch: str = ""  # category | MG01 | MG02
    factory: str | None = None
    files_sent: date | None = None  # recorded in DesignFlow
    requested: date | None = None  # typed in Master Data; used when mail gives no files date

    def __post_init__(self) -> None:
        # Files dated after the photos, or before the submission, belong to another round.
        if self.files_sent and not self.submitted <= self.files_sent <= self.photos:
            self.files_sent = None


@dataclass
class Reading:
    """What the mail shows about one sample; every date has its words."""

    product_type: str | None = None
    files_sent: date | None = None
    reason: str = "not_stated"
    proof: dict[str, Any] = field(default_factory=dict)


@dataclass
class Verdict:
    step: str
    late_days: int | None = None
    spans: dict[str, dict[str, int]] = field(default_factory=dict)


# -------------------------------------------------------- DesignFlow's dates


def build_sample(
    item_id: int, sku: str, description: str, records: list[tuple[str, date, str]]
) -> Sample | None:
    """Follow one item's licensing records; None without submission, approval and photos.

    Sampling may run beside the approval, so the approval can follow the photos.
    """
    records = sorted(records, key=lambda r: r[1])
    photos = next((on for status, on, _ in records if status == PHOTOS), None)
    submitted = next((on for status, on, _ in records if status == "Concept Submitted"), None)
    if photos is None or submitted is None or submitted > photos:
        return None
    waiting = refused = approved = None
    reviews: list[tuple[date, date]] = []
    revisions: list[tuple[date, date]] = []
    submissions = 0
    licensor = ""
    for status, on, by in records:
        if on < submitted or (on > photos and approved):
            continue
        if status in SUBMITTED:
            if refused:
                revisions.append((refused, on))
                refused = None
            waiting = on
            submissions += 1
        elif status in APPROVED + REFUSED:
            if by.upper() != "POP":
                licensor = by.upper() or licensor
            if waiting:
                reviews.append((waiting, on))
                waiting = None
            approved, refused = (on, None) if status in APPROVED else (None, on)
    if approved is None:
        return None
    return Sample(
        item_id, sku, description, licensor, submitted, approved, photos,
        reviews, revisions, submissions,
    )


def read_designflow(settings: Settings, since: date) -> tuple[list[Sample], StageDays]:
    """Samples photographed since ``since``, and the live stage days. Read-only."""
    url = settings.order_history_database_url or settings.dflow_directory_database_url
    if not url:
        raise LateSampleError("no DesignFlow database address is set")
    with psycopg.connect(url, connect_timeout=10, prepare_threshold=None, **NETWORK_LIMITS) as src:
        src.read_only = True
        days: StageDays = defaultdict(dict)
        for key, stage, scope, duration in src.execute(STAGE_DAYS_SQL).fetchall():
            days[(key, stage)][scope] = float(duration)
        for stage in (REVIEW, RE_REVIEW, SAMPLING):
            if not days.get(stage):
                raise LateSampleError(f"DesignFlow's stage lists hold no days for {stage}")
        by_item: dict[int, list[tuple[str, date, str]]] = defaultdict(list)
        statuses = [*SUBMITTED, *APPROVED, *REFUSED, PHOTOS]
        for item_id, status, when, by in src.execute(RECORDS_SQL, (statuses,)).fetchall():
            at = parse_event_date(when)
            if at:
                by_item[item_id].append((status, at.date(), by))
        recent = [
            i for i, records in by_item.items()
            if any(s == PHOTOS and on >= since for s, on, _ in records)
        ]
        samples: list[Sample] = []
        for item_id, sku, description, merch, sent in src.execute(ITEMS_SQL, (recent,)).fetchall():
            sample = build_sample(item_id, sku, description, by_item[item_id])
            if sample is None or sample.photos < since:
                continue
            sent_at = parse_event_date(sent) if sent else None
            samples.append(replace(  # a new Sample, so its files date is checked
                sample, merch=merch, files_sent=sent_at.date() if sent_at else None
            ))
        skus = [s.sku for s in samples]
        ordered: dict[str, date] = dict(src.execute(ORDERS_SQL, {"skus": skus}).fetchall())
        factories: dict[str, str] = dict(src.execute(FACTORIES_SQL, (skus,)).fetchall())
        requested: dict[str, set[date]] = defaultdict(set)
        for sku, typed in src.execute(REQUESTS_SQL, (skus,)).fetchall():
            requested[sku] |= _dates_in(typed)
    for sample in samples:
        # A typing error (another year) or another round's date falls outside this round.
        this_round = [on for on in requested[sample.sku] if sample.submitted <= on <= sample.photos]
        sample.requested = max(this_round, default=None)
        sample.ordered = ordered.get(sample.sku)
        sample.factory = factories.get(sample.sku)
    return samples, dict(days)


# --------------------------------------------------------- the factory's mail


def _flat(text: str) -> str:
    return " ".join(text.split()).casefold()


def _passages(conn: Any, sample: Sample) -> list[dict[str, Any]]:
    """The dated lines of every factory thread naming this item, then other mail naming it.

    A thread repeats its whole list in each reply, so a line is kept once.
    """
    since = sample.submitted - timedelta(days=30)
    until = sample.photos + timedelta(days=14)
    vis_sql, vis_params = source_visible_sql("src")
    found = [*vis_params, sample.sku.lower(), since, until]
    naming = (
        "FROM cmap.chunk c JOIN cmap.source src ON src.id = c.source_id "
        f"AND src.origin = 'email' AND {vis_sql} "
        "WHERE c.fts_simple @@ plainto_tsquery('simple', %s) "
        "AND src.effective_date::date BETWEEN %s AND %s "
        "AND src.title !~* '^Mail attachment' "
    )
    lines = conn.execute(
        f"WITH thread AS (SELECT DISTINCT src.id {naming} AND src.title ~* %s) "
        "SELECT min(t.id::text), m[1] FROM thread t JOIN cmap.chunk c ON c.source_id = t.id "
        "CROSS JOIN LATERAL regexp_matches(c.text, %s, 'g') m GROUP BY m[1]",
        [*found, THREAD_TITLE, LINE_SQL],
    ).fetchall()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for source_id, text in sorted(lines, key=lambda row: -len(row[1])):
        on = min(_dates_in(text[:12]), default=None)
        same = re.sub(r"\W", "", text)[:60].casefold()
        if on is None or not since <= on <= until or same in seen:
            continue
        seen.add(same)
        out.append({"source_id": source_id, "date": on, "title": "",
                    "text": " ".join(text.split())[:MAX_LINE_CHARS]})
    out = sorted(out, key=lambda p: (p["date"], p["text"]))[:MAX_LINES]
    for source_id, on, title, text in conn.execute(
        f"SELECT src.id::text, src.effective_date::date, src.title, c.text {naming} "
        "AND src.title !~* %s ORDER BY src.effective_date, src.id, c.ordinal LIMIT 40",
        [*found, THREAD_TITLE],
    ).fetchall():
        same = _flat(text)[-200:]  # replies differ in who is named first
        if same in seen or len(seen) >= MAX_LINES + MAX_PASSAGES:
            continue
        seen.add(same)
        out.append({
            "source_id": source_id, "date": on, "title": title or "",
            "text": text[:MAX_PASSAGE_CHARS],
        })
    for n, passage in enumerate(out, start=1):
        passage["key"] = f"p{n}"
    return out


def _dates_in(text: str, year_of_short: int | None = None) -> set[date]:
    """Dates written in the text; "11/16" counts only when its year is given."""
    written = [
        (y1, m1, d1) if y1 else (f"20{y2[-2:]}", m2, d2)
        for y1, m1, d1, m2, d2, y2 in DATE_RE.findall(text)
    ]
    if year_of_short:
        written += [(str(year_of_short), m, day) for m, day in SHORT_DATE_RE.findall(text)]
    found: set[date] = set()
    for year, month, day in written:
        try:
            found.add(date(int(year), int(month), int(day)))
        except ValueError:
            continue
    return found


def _quoted(entry: Any, passages: dict[str, dict[str, Any]], sku: str) -> dict[str, Any] | None:
    """The passage an answer rests on; None unless its words are really there."""
    if not isinstance(entry, dict):
        return None
    passage = passages.get(str(entry.get("passage")))
    quote = str(entry.get("quote") or "")
    if passage is None or len(_flat(quote)) < 4 or _flat(quote) not in _flat(passage["text"]):
        return None
    # One line of a running list is about the items it names; a whole mail is about many.
    about = quote if passage["title"] else passage["text"]
    named = set(SKU_RE.findall(about.upper()))
    left_out = LEFT_OUT_RE.search(about)
    if named and sku not in named and not left_out:
        return None
    # "Only AAA is still pending" is no proof that AAA was sent.
    ours = [part for part in re.split(r"[.;:!?](?=\s)|\bonly\b", about.upper()) if sku in part]
    if ours and all(LEFT_OUT_RE.search(part) for part in ours):
        return None
    return passage


def _shown_date(
    entry: Any, passages: dict[str, dict[str, Any]], sample: Sample
) -> date | None:
    """A date the quoted words show: written in them, or the day the mail was sent."""
    passage = _quoted(entry, passages, sample.sku)
    if passage is None:
        return None
    # A short quote can omit the exception elsewhere in the same message.
    for clause in re.split(r"[.;!?](?=\s)|\bonly\b", passage["text"], flags=re.I):
        if LEFT_OUT_RE.search(clause) and (
            sample.sku in clause.upper()
            or (not SKU_RE.search(clause.upper()) and (
                re.search(r"\bthis (?:item|sku)\b", clause, re.I)
                or _flat(str(entry["quote"])) in _flat(clause)
            ))
        ):
            return None
    try:
        on = date.fromisoformat(str(entry.get("date")))
    except ValueError:
        return None
    shown = _dates_in(str(entry["quote"]), passage["date"].year) or {passage["date"]}
    return on if on in shown and sample.submitted <= on <= sample.photos else None


def check_reading(
    reply: dict[str, Any], passages: list[dict[str, Any]], sample: Sample, product_types: set[str]
) -> Reading:
    """Keep only what the mail's own words show."""
    by_key = {p["key"]: p for p in passages}
    out = Reading()
    if str(reply.get("product_type")) in product_types:
        out.product_type = str(reply["product_type"])
    entry = reply.get("files_sent")
    out.files_sent = _shown_date(entry, by_key, sample)
    if out.files_sent and isinstance(entry, dict):
        source_id = by_key[str(entry["passage"])]["source_id"]
        out.proof["files_sent"] = {**entry, "source_id": source_id}
    entry = reply.get("reason")
    passage = _quoted(entry, by_key, sample.sku)
    if passage and isinstance(entry, dict) and str(entry.get("kind")) in REASONS:
        out.reason = str(entry["kind"])
        out.proof["reason"] = {**entry, "source_id": passage["source_id"]}
    return out


def _parse(content: str) -> dict[str, Any]:
    try:
        payload = parse_json_reply(content)
    except ValueError as exc:
        raise LateSampleError("late sample reply is not JSON") from exc
    if not isinstance(payload, dict):
        raise LateSampleError("late sample reply is not an object")
    return payload


def _post_chat(messages: list[dict[str, Any]], settings: Settings) -> dict[str, Any]:
    return stage_chat(
        SEAT,
        messages,
        settings,
        max_tokens=2000,
        response_format={"type": "json_object"},
        timeout=120.0,
        error_cls=LateSampleError,
        label="late sample",
        parse=_parse,
    )


def _prompt(sample: Sample, passages: list[dict[str, Any]], product_types: set[str]) -> str:
    mail = "\n\n".join(
        f"[{p['key']}] sent {p['date']} | {p['title'][:120]}\n{p['text']}" if p["title"]
        else f"[{p['key']}] {p['text']}" for p in passages
    )
    text = PROMPT_PATH.read_text(encoding="utf-8")
    for name, value in (
        ("sku", sample.sku), ("description", sample.description[:300]),
        ("merch", sample.merch or "not recorded"),
        ("submitted", str(sample.submitted)), ("approved", str(sample.approved)),
        ("photos", str(sample.photos)),
        ("product_types", json.dumps(sorted(product_types), ensure_ascii=False)),
        ("passages", mail or "(no mail names this item)"),
    ):
        text = text.replace("{{" + name + "}}", value)
    return text


# ----------------------------------------------------------- naming the step


def _days(spells: list[tuple[date, date]], start: date, end: date) -> int:
    return sum(max(0, (min(b, end) - max(a, start)).days) for a, b in spells)


def judge(sample: Sample, reading: Reading, days: StageDays) -> Verdict:
    """Compare each step with its allowed days and name the one furthest over."""
    scope = LICENSOR_SCOPE.get(sample.licensor, "")
    review = days[REVIEW].get(scope)
    again = days[RE_REVIEW].get(scope)
    sampling = days[SAMPLING].get(reading.product_type or "")
    if review is None or sampling is None or (sample.submissions > 1 and again is None):
        return Verdict("not_judged")
    review_allowed = int(review + (again or 0) * (sample.submissions - 1))
    making_allowed = int(sampling)
    files = sample.files_sent or reading.files_sent or sample.requested
    # Only a customer's order excuses a wait, and only when our files came after it.
    # Asking the factory late is our own delay.
    ready, order = sample.approved, sample.ordered
    if order and files and ready < order <= files:
        ready = order
    wait = (ready - sample.approved).days
    # Files sent, or photos taken, before the approval: sampling ran beside it, so the
    # licensor's days held up nothing after our files went out.
    beside = sample.approved > min(files or sample.photos, sample.photos)
    held = (files or sample.submitted) if beside else sample.approved
    spans = {
        "licensor_approval": {
            "actual": _days(sample.reviews, sample.submitted, held), "allowed": review_allowed,
        },
        "our_revision": {
            "actual": _days(sample.revisions, sample.submitted, sample.photos), "allowed": 0,
        },
    }
    # Only the days our files took count toward the deadline: files sent at once leave
    # the factory no spare days to hide in.
    files_days = FILES_ALLOWED_DAYS
    if files:
        waited = max(0, (files - ready).days)
        files_days = min(waited, FILES_ALLOWED_DAYS)
        no_order = order is None or order > files
        unexplained = no_order and waited > FILES_UNEXPLAINED_DAYS
        spans[UNEXPLAINED_WAIT if unexplained else "files_sent"] = {
            "actual": waited, "allowed": FILES_ALLOWED_DAYS,
        }
        # Days we spent changing the design after the files went out are not the factory's.
        changing = _days(sample.revisions, files, sample.photos)
        spans["factory"] = {
            "actual": (sample.photos - files).days - changing, "allowed": making_allowed,
        }
    else:
        spans["cause_not_known"] = {
            "actual": (sample.photos - (sample.submitted if beside else ready)).days,
            "allowed": FILES_ALLOWED_DAYS + making_allowed,
        }
    allowed = review_allowed + files_days + making_allowed
    total = (sample.photos - sample.submitted).days
    if total <= allowed:
        return Verdict("on_time", total - allowed, spans)
    if total - wait <= allowed:
        return Verdict("waiting_for_order", total - wait - allowed, spans)
    over = {step: s["actual"] - s["allowed"] for step, s in spans.items()}
    worst = max(over, key=lambda step: over[step])
    # Days no recorded step covers, such as an approved design opened again.
    unseen = total - wait - sum(s["actual"] for s in spans.values())
    known = worst != UNEXPLAINED_WAIT and over[worst] > max(0, unseen)
    step = worst if known else "cause_not_known"
    return Verdict(step, total - wait - allowed, spans)


# ------------------------------------------------------------- the daily run


def _stored(conn: Any) -> dict[int, tuple[str, Reading]]:
    out: dict[int, tuple[str, Reading]] = {}
    for item_id, read_hash, raw in conn.execute(
        "SELECT item_id, read_hash, reading FROM cmap.sample_delay"
    ).fetchall():
        files_sent = date.fromisoformat(raw["files_sent"]) if raw.get("files_sent") else None
        out[item_id] = (read_hash, Reading(
            raw.get("product_type"), files_sent,
            raw.get("reason") or "not_stated", raw.get("proof") or {},
        ))
    return out


def purge_withdrawn_sources(conn: Any, source_ids: list[str]) -> None:
    """Forget readings whose lineage or stored proof names a withdrawn source."""
    conn.execute(
        "DELETE FROM cmap.sample_delay d WHERE d.source_ids && %(ids)s::uuid[] "
        "OR d.reading->>'source_id' = ANY(%(ids)s::text[]) "
        "OR EXISTS (SELECT 1 FROM jsonb_path_query(d.reading->'proof', "
        "'lax $.**.source_id') AS evidence(id) "
        "WHERE evidence.id #>> '{}' = ANY(%(ids)s::text[]))",
        {"ids": source_ids},
    )


def _save(conn: Any, sample: Sample, reading: Reading, verdict: Verdict, read_hash: str) -> None:
    source_ids = sorted({p["source_id"] for p in reading.proof.values()})
    if source_ids:
        # A refresh may finish reading after a withdrawal. Hold the source
        # rows through the write so a concurrent withdrawal must purge it.
        visible, params = source_visible_sql("s")
        live = conn.execute(
            f"SELECT s.id FROM cmap.source s WHERE s.id = ANY(%s::uuid[]) AND {visible} "
            "ORDER BY s.id FOR SHARE",
            [source_ids, *params],
        ).fetchall()
        if len(live) != len(source_ids):
            return
    raw = {
        "product_type": reading.product_type,
        "files_recorded": (sample.files_sent or sample.requested) is not None,
        "files_sent": reading.files_sent and reading.files_sent.isoformat(),
        "reason": reading.reason, "proof": reading.proof,
    }
    conn.execute(
        "INSERT INTO cmap.sample_delay (item_id, sku, licensor, product_type, factory, "
        "approved_on, photos_on, step, late_days, reason, spans, reading, read_hash, source_ids) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::uuid[]) "
        "ON CONFLICT (item_id) DO UPDATE SET sku = EXCLUDED.sku, licensor = EXCLUDED.licensor, "
        "product_type = EXCLUDED.product_type, factory = EXCLUDED.factory, "
        "approved_on = EXCLUDED.approved_on, photos_on = EXCLUDED.photos_on, "
        "step = EXCLUDED.step, late_days = EXCLUDED.late_days, reason = EXCLUDED.reason, "
        "spans = EXCLUDED.spans, reading = EXCLUDED.reading, read_hash = EXCLUDED.read_hash, "
        "source_ids = EXCLUDED.source_ids, judged_at = now()",
        (
            sample.item_id, sample.sku, sample.licensor, reading.product_type, sample.factory,
            sample.approved, sample.photos, verdict.step, verdict.late_days, reading.reason,
            Json(verdict.spans), Json(raw), read_hash,
            source_ids,
        ),
    )


def refresh_late_samples(settings: Settings | None = None) -> dict[str, int]:
    """Judge the last year's samples, newest first; read only mail that changed.

    A sample whose mail did not change costs nothing: it is judged again from
    the stored reading, so a changed stage list counts the same day.
    """
    cfg = settings or get_settings()
    if stage_model(cfg, SEAT) is None:
        raise LateSampleError(f"no model on the {SEAT} seat")
    samples, days = read_designflow(cfg, date.today() - timedelta(days=WINDOW_DAYS))
    samples.sort(key=lambda s: (s.photos, s.item_id), reverse=True)
    product_types = set(days[SAMPLING])
    deadline = time.monotonic() + RUN_SECONDS
    stats: Counter[str] = Counter(samples=len(samples), read=0, failed=0, waiting=0)
    due: list[tuple[Sample, list[dict[str, Any]], str, str]] = []
    with get_pool().connection() as conn:
        stored = _stored(conn)
        for sample in samples:
            if sample.licensor not in LICENSOR_SCOPE:
                stats["no_stage_days"] += 1
                continue
            if len(due) >= MAX_READS or time.monotonic() >= deadline:
                stats["waiting"] += 1
                continue
            passages = _passages(conn, sample)
            prompt = _prompt(sample, passages, product_types)
            read_hash = hashlib.sha256(prompt.encode()).hexdigest()
            old = stored.get(sample.item_id)
            if old and old[0] == read_hash:
                verdict = judge(sample, old[1], days)
                _save(conn, sample, old[1], verdict, read_hash)
                stats[verdict.step] += 1
            else:
                due.append((sample, passages, prompt, read_hash))
        conn.commit()

    def read(prompt: str) -> dict[str, Any] | None:
        if time.monotonic() >= deadline:
            return None
        return _parse(message_content(_post_chat([{"role": "user", "content": prompt}], cfg)))

    last_error: Exception | None = None
    with ThreadPoolExecutor(thread_name_prefix="brain-job", max_workers=WORKERS) as pool:
        calls = [(job, pool.submit(read, job[2])) for job in due]
        for (sample, passages, _, read_hash), call in calls:
            try:
                reply = call.result()
            except Exception as exc:  # noqa: BLE001 - one unread item never hides the others
                logger.warning("late sample read failed: %s", type(exc).__name__)
                stats["failed"] += 1
                last_error = exc
                continue
            if reply is None:
                stats["waiting"] += 1
                continue
            reading = check_reading(reply, passages, sample, product_types)
            verdict = judge(sample, reading, days)
            with get_pool().connection() as conn:
                _save(conn, sample, reading, verdict, read_hash)
                conn.commit()
            stats["read"] += 1
            stats[verdict.step] += 1
    if last_error and not stats["read"]:
        raise LateSampleError(f"no late sample could be read: {last_error}") from last_error
    return dict(stats)


# -------------------------------------------------------------- the pattern

STEP_WORDS = {
    "licensor_approval": "the licensor's approval",
    "our_revision": "our revision after the licensor asked for changes",
    "files_sent": "sending our design files to the factory",
    "factory": "making the sample at the factory",
}


def _suggestion(step: str, by: str, name: str, spans: list[dict[str, int]]) -> str:
    """The stage time three of four batches would have met, when most miss the present one."""
    actual = sorted(s["actual"] for s in spans)
    allowed = round(statistics.median(s["allowed"] for s in spans))
    middle = statistics.median(actual)
    if middle <= allowed:
        return ""
    if step in ("files_sent", "our_revision"):
        return f"Shorten this step: it usually takes {middle:g} days, against {allowed}."
    if (step, by) not in (("factory", "product_type"), ("licensor_approval", "licensor")):
        return ""
    needed = actual[math.ceil(0.75 * len(actual)) - 1]
    return f"Plan {needed} days for this stage for {name}, not {allowed}."


def _batches(conn: Any, today: date | None) -> list[tuple[Any, ...]]:
    """The past year's judged batches, each by its latest sample."""
    since = (today or date.today()) - timedelta(days=WINDOW_DAYS)
    batches: dict[tuple[Any, ...], tuple[Any, ...]] = {}
    for row in conn.execute(
        "SELECT licensor, approved_on, photos_on, product_type, factory, step, reason, spans "
        "FROM cmap.sample_delay WHERE photos_on >= %s AND step <> 'not_judged' "
        "ORDER BY late_days DESC NULLS LAST, item_id",
        (since,),
    ).fetchall():
        batches.setdefault(row[:3], row)
    return list(batches.values())


def load_batch_causes(conn: Any, today: date | None = None) -> Counter[str]:
    """How many judged batches each main cause has, on time included."""
    return Counter(row[5] for row in _batches(conn, today))


def load_patterns(conn: Any, today: date | None = None) -> list[dict[str, Any]]:
    """Which step runs over, how often and by how much, for whom. Worst first.

    Holds factory and licensor names and no person, mail or item. Who may see it
    is the caller's decision.
    """
    groups: dict[tuple[str, str, str], list[tuple[str, str, dict[str, int]]]] = defaultdict(list)
    for licensor, _, _, product_type, factory, main, reason, spans in _batches(conn, today):
        for step in STEP_WORDS:
            if step not in spans:
                continue
            for by, name in (
                ("all", "all samples"), ("licensor", licensor),
                ("product_type", product_type), ("factory", factory),
            ):
                if name:
                    groups[(step, by, name)].append((main, reason, spans[step]))
    out = []
    for (step, by, name), rows in groups.items():
        over = [s["actual"] - s["allowed"] for _, _, s in rows if s["actual"] > s["allowed"]]
        if len(rows) < MIN_BATCHES or not over:
            continue
        why = Counter(r for main, r, _ in rows if main == step and r in REASONS)
        out.append({
            "step": step, "step_words": STEP_WORDS[step], "by": by, "name": name,
            "batches": len(rows), "over": len(over),
            "main_cause": sum(main == step for main, _, _ in rows),
            "days_over": statistics.median(over),
            "reason": REASONS[why.most_common(1)[0][0]] if why else "not stated",
            "suggestion": _suggestion(step, by, name, [s for _, _, s in rows]),
        })
    return sorted(out, key=lambda p: (-p["main_cause"], -p["over"], p["step"], p["by"], p["name"]))


def load_record_gap(conn: Any, today: date | None = None) -> dict[str, int]:
    """How often no record said when the factory got our files, and what that hid.

    Counted in late batches: how many there were, how many had no recorded
    date, how many stayed without a cause because mail gave none either, and how
    many have no cause because our files waited long with no customer's order in sight.
    """
    since = (today or date.today()) - timedelta(days=WINDOW_DAYS)
    late, unrecorded, hidden, waited = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE NOT recorded), "
        "count(*) FILTER (WHERE NOT recorded AND NOT dated AND NOT waited AND unknown), "
        "count(*) FILTER (WHERE waited AND unknown) FROM ("
        "  SELECT bool_or(coalesce((reading->>'files_recorded')::boolean, false)) AS recorded, "
        "    bool_or(spans ? 'files_sent') AS dated, bool_or(spans ? %s) AS waited, "
        "    bool_and(step = 'cause_not_known') AS unknown "
        "  FROM cmap.sample_delay WHERE photos_on >= %s "
        "    AND step NOT IN ('on_time', 'waiting_for_order', 'not_judged') "
        "  GROUP BY licensor, approved_on, photos_on) batch",
        (UNEXPLAINED_WAIT, since),
    ).fetchone()
    return {
        "late": late, "not_recorded": unrecorded, "cause_hidden": hidden,
        "waited_no_order": waited,
    }


def admin_report(conn: Any) -> dict[str, Any] | None:
    """Show the latest review in the admin feed without exposing mail or item details."""
    gap = load_record_gap(conn)
    if not gap["late"]:
        return None
    counts = conn.execute(
        "SELECT step, count(*), max(judged_at) FROM cmap.sample_delay "
        "WHERE photos_on >= %s AND step NOT IN ('on_time', 'waiting_for_order', 'not_judged') "
        "GROUP BY step ORDER BY count(*) DESC, step",
        (date.today() - timedelta(days=WINDOW_DAYS),),
    ).fetchall()
    if not counts:
        return None
    judged = max(row[2] for row in counts)
    lines = [
        f"{gap['late']} late batches in the past year. Missing file dates hid the cause "
        f"in {gap['cause_hidden']} batches.",
        "Late items by main cause: " + ", ".join(
            f"{STEP_WORDS.get(step, 'cause not known')} ({count})" for step, count, _ in counts
        ),
    ]
    if gap["waited_no_order"]:
        lines.append(
            f"Cause not known: files sent more than {FILES_UNEXPLAINED_DAYS} days after "
            f"approval, no order found by then ({gap['waited_no_order']} batches). The "
            f"{FILES_UNEXPLAINED_DAYS} days are our assumption until staff confirm them."
        )
    patterns = load_patterns(conn)[:10]
    for pattern in patterns:
        lines.append(
            f"{pattern['name']} — {pattern['step_words']} exceeded the plan in "
            f"{pattern['over']} of {pattern['batches']} batches by a median of "
            f"{pattern['days_over']:g} days. {pattern['suggestion']}".rstrip()
        )
    return {
        "id": "late_samples", "job_key": "late_samples", "name": "Late samples",
        "status": "done", "started_at": judged.isoformat(), "error": None,
        "summary_md": "\n".join(lines), "findings": patterns,
    }
