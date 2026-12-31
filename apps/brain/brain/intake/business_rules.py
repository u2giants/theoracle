"""POP Business Logic Library → policy knowledge (#768 C1-BR).

Reads ``popcre/shared-db`` branch ``main`` folder ``docs/business-rules/``
(public repository, no token) and stores one ``cmap.source`` per topic and one
passage per section. Every passage carries its rule status (Settled, Proposed,
Historical or Unknown), authority, effective date, library commit and a
permalink, in ``cmap.chunk.locator``.

Policy passages are not observed events: sources are stored already read
(``read_state = 'read'``, tier ``full``) and outside the company map (``map_eligible =
false``), so event, relation, flow and decision extraction never see them.
See ``docs/business-rules-in-oracle.md``. No LLM calls; embeddings only.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx
from psycopg.types.json import Json

from brain.config import Settings, get_settings
from brain.constitution import clear_cache
from brain.db import get_pool
from brain.standard_terms import PAGE, sync_page

logger = logging.getLogger(__name__)

ORIGIN = "business_rules"
REPO = "popcre/shared-db"
FOLDER = "docs/business-rules"
SYNC_INTERVAL_SECONDS = 6 * 3600
MAX_SECTION_CHARS = 6000
# Bump when parsing or passage text changes, so every topic is stored again.
PARSER_VERSION = "6"
# Library navigation pages, not rules.
SKIP_FILES = {"README.md", "application-map.md"}
SKIP_PREFIXES = ("audit-inventory",)

_STATUS_ALIASES = {
    "settled": "Settled",
    "proposed": "Proposed",
    "historical": "Historical",
    "retired": "Historical",
    "superseded": "Historical",
    "unknown": "Unknown",
}
_WORD = r"(Settled|Proposed|Historical|Retired|Superseded|Unknown)"
# "**Status:** Settled" or "**Status: Settled. Authority: … Effective: …**"
_MARKER = re.compile(r"\*\*Status:\*{0,2}\s*" + _WORD, re.IGNORECASE)
# "**Settled, December 13, 2026 (owner statement, Albert Hazan, chat).**"
# also "**Settled - Albert Hazan, 2026-12-17.**", "**Settled by …**" and "**Settled 2026-11-24 (…).**"
_LEAD = re.compile(
    r"^\*\*" + _WORD + r"(?:(?:[,.:]\s*|\s+(?=\()"
    r"|(?:\s+[-–—]\s+|\s+by\s+|\s+(?=\d{4}-\d{2}-\d{2})))([^*]*))?\*\*",
    re.IGNORECASE,
)
_LONG_DATE = re.compile(r"([A-Z][a-z]+ \d{1,2}, \d{4})")
_HEADING_PAREN = re.compile(r"\(\s*" + _WORD + r"\b([^)]*)\)", re.IGNORECASE)
_AUTHORITY = re.compile(
    r"Authority:\*{0,2}\s*(.+?)(?=\.\s*Effective:|\.?\*\*|\n\n|$)",
    re.IGNORECASE | re.DOTALL,
)
_EFFECTIVE = re.compile(r"Effective:\s*(\d{4}-\d{2}-\d{2})", re.IGNORECASE)
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")

Status = tuple[str, str | None, str | None]  # status, authority, effective date


@dataclass
class Section:
    heading_path: list[str]
    anchor: str
    text: str
    status: str
    authority: str | None = None
    effective_date: str | None = None
    open_part: str = ""  # its status in words, when that names a part that is not settled


@dataclass
class Topic:
    path: str
    title: str
    status: str | None
    authority: str | None
    sections: list[Section] = field(default_factory=list)


def github_anchor(heading: str, seen: dict[str, int]) -> str:
    """GitHub's heading anchor (lowercase, punctuation dropped, spaces → '-')."""
    text = re.sub(r"[*`]", "", heading).strip().lower()
    slug = re.sub(r"[^\w\- ]", "", text).replace(" ", "-")
    n = seen.get(slug, 0)
    seen[slug] = n + 1
    return slug if n == 0 else f"{slug}-{n}"


def _norm(word: str) -> str:
    return _STATUS_ALIASES[word.strip().lower()]


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", value.replace("*", "")).strip().rstrip(".")


def _first_sentence(text: str) -> str:
    return re.split(r"\.\s+(?=[A-Z])", text, maxsplit=1)[0].rstrip(".")


def _marker(block: str) -> Status | None:
    """Status, authority and effective date from the first lines of a block."""
    head = "\n".join(block.strip().splitlines()[:6])
    m = _MARKER.search(head)
    if not m:
        return _lead_marker(head)
    para = head[m.start() :].split("\n\n", 1)[0]
    auth = _AUTHORITY.search(para)
    eff = _EFFECTIVE.search(para)
    authority = _clean(auth.group(1)) if auth else None
    return (
        _norm(m.group(1)),
        authority,
        eff.group(1) if eff else None,
    )


def _open_part(block: str) -> str:
    """The status of a settled section that names an open part, else "".

    E.g. "Settled for moving forward; Proposed for moving back".
    """
    head = "\n".join(block.strip().splitlines()[:6])
    m = _MARKER.search(head) or _LEAD.match(head)
    if not m:
        return ""
    stated = m[0] if m.re is _LEAD else head[m.start() :].split("\n\n", 1)[0]
    stated = re.split(r"\s*Authority:", _clean(stated).removeprefix("Status:"), maxsplit=1)[0]
    if not re.search(r"\b(?:proposed|unknown|not approved)\b", stated, re.IGNORECASE):
        return ""
    return stated.strip().rstrip(".")


def _lead_marker(head: str) -> Status | None:
    """A section opening with a bold status sentence, e.g. ``**Settled, <date> (<who>).**``."""
    m = _LEAD.match(head.strip())
    if not m:
        return None
    rest = m.group(2) or ""
    paren = re.search(r"\(([^)]*)\)", rest)
    stated = _clean(rest[: paren.start()] if paren else rest).rstrip(":")
    date = _DATE.fullmatch(stated) or _LONG_DATE.fullmatch(stated)
    # Who settled it stands before the brackets, unless only a date does.
    authority = (
        _clean(paren.group(1))
        if paren and (date or not stated)
        else (None if date else stated)
    ) or None
    effective = stated if _DATE.fullmatch(stated) else None
    long_date = _LONG_DATE.fullmatch(stated)
    if effective is None and long_date:
        try:
            effective = (
                datetime.strptime(long_date.group(1), "%B %d, %Y").date().isoformat()
            )
        except ValueError:
            effective = None
    return _norm(m.group(1)), authority, effective


def plain(text: str) -> str:
    """Markdown → plain prose, so answers can quote it verbatim.

    Soft line breaks inside a paragraph become spaces; bold/italic/code marks
    and link targets are dropped; list items and paragraphs stay on their own
    lines.
    """
    lines: list[str] = []
    fence: str | None = None
    for line in text.splitlines():
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if fence:
            if (
                marker
                and marker.group(1).startswith(fence)
                and not line[marker.end() :].strip()
            ):
                fence = None
                lines.append("")
            else:
                lines.append(line)
            continue
        if marker:
            fence = marker.group(1)
            lines.append("")
            continue
        s = line.strip()
        s = re.sub(r"!?\[([^\]]+)\]\([^)]*\)", r"\1", s)
        s = re.sub(
            r"(`+)(.+?)\1|\*\*(.+?)\*\*|(?<!\w)__(.+?)__(?!\w)"
            r"|(?<![\w*])\*(?!\s)([^*]+?)\*(?!\w)",
            lambda m: next(group for group in m.groups()[1:] if group is not None),
            s,
        )
        starts_block = (
            not s or re.match(r"^([-*+]|\d+[.)]|>|\|)\s", s) or s.startswith("|")
        )
        if lines and lines[-1] and not starts_block and not lines[-1].startswith("|"):
            lines[-1] = f"{lines[-1]} {s}"
        elif s or (lines and lines[-1]):
            lines.append(s)
    return "\n".join(lines).strip("\n")


def _heading_status(title: str) -> Status | None:
    m = _HEADING_PAREN.search(title)
    if m:
        rest = [p.strip() for p in m.group(2).split(",") if p.strip()]
        dates = [p for p in rest if _DATE.fullmatch(p)]
        others = [p for p in rest if not _DATE.fullmatch(p)]
        return (
            _norm(m.group(1)),
            (others[0] if others else None),
            (dates[0] if dates else None),
        )
    low = title.strip().lower()
    for word in ("unknown", "proposed", "historical"):
        if low.startswith(word):
            return _norm(word), None, None
    return None


def _strip_front_matter(md: str) -> str:
    if md.startswith("---"):
        end = md.find("\n---", 3)
        if end != -1:
            return md[end + 4 :].lstrip("\n")
    return md


def parse_topic(path: str, md: str) -> Topic:
    """Split one library page into sections with their effective status.

    Precedence: the section's own marker, then its heading, then the nearest
    ancestor section, then the page. Retired/Superseded → Historical. No
    status anywhere → Unknown (never Settled).
    """
    blocks: list[tuple[int, str, list[str]]] = []
    cur: tuple[int, str, list[str]] = (0, "", [])
    in_fence = False
    for line in _strip_front_matter(md).splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
        m = None if in_fence else _HEADING.match(line)
        if m:
            blocks.append(cur)
            cur = (len(m.group(1)), m.group(2), [])
        else:
            cur[2].append(line)
    blocks.append(cur)

    title = next((h for lvl, h, _ in blocks if lvl == 1), path.rsplit("/", 1)[-1])
    page_text = "\n".join("\n".join(ls) for lvl, _h, ls in blocks if lvl <= 1)
    page = _marker(page_text)
    page_auth = re.search(r"\*\*Authority:\*\*\s*(.+?)(?:\n\n|$)", page_text, re.DOTALL)
    authority = (page[1] if page and page[1] else None) or (
        _first_sentence(_clean(page_auth.group(1))) if page_auth else None
    )
    effective = page[2] if page else None
    page_status: Status = (page[0] if page else "Unknown", authority, effective)
    page_open = _open_part(page_text) if page_status[0] == "Settled" else ""
    topic = Topic(path, title, page[0] if page else None, authority)

    seen: dict[str, int] = {}
    stack: list[tuple[int, str, Status, str]] = []
    for level, heading, blines in blocks:
        text = "\n".join(blines).strip()
        if level <= 1:
            if level == 1:
                github_anchor(heading, seen)
            if text:
                topic.sections.append(Section([title], "", text, *page_status, page_open))
            continue
        anchor = github_anchor(heading, seen)
        while stack and stack[-1][0] >= level:
            stack.pop()
        parent, parent_open = stack[-1][2:] if stack else (page_status, page_open)
        own = _marker(text) or _heading_status(heading)
        open_part = _open_part(text) if own is not None and own[0] == "Settled" else ""
        if own is None:
            own, open_part = parent, parent_open
            if re.match(r"\*\*" + _WORD + r"\b", text, re.IGNORECASE):
                logger.warning(
                    "business rules: status opening not recognised, %s taken: %s › %s",
                    own[0],
                    path,
                    heading,
                )
        elif own[0] == parent[0] and own[1] is None:
            own = (own[0], parent[1], own[2] or parent[2])
        stack.append((level, heading, own, open_part))
        if text:
            names = [title] + [h for _lvl, h, _s, _p in stack]
            topic.sections.append(Section(names, anchor, text, *own, open_part))
    return topic


def _split(text: str, limit: int = MAX_SECTION_CHARS) -> list[str]:
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    cur = ""
    for para in text.split("\n\n"):
        if cur and len(cur) + len(para) + 2 > limit:
            parts.append(cur)
            cur = ""
        while len(para) > limit:
            parts.append(para[:limit])
            para = para[limit:]
        cur = f"{cur}\n\n{para}" if cur else para
    if cur:
        parts.append(cur)
    return parts


def permalink(commit: str, path: str, anchor: str) -> str:
    url = f"https://github.com/{REPO}/blob/{commit}/{path}"
    return f"{url}#{anchor}" if anchor else url


def status_label(
    status: str, authority: str | None, effective: str | None, *, open_part: str = ""
) -> str:
    """The rule label shown to the answer model and to people."""
    if status == "Settled" and open_part:
        return f"[POP RULE — PARTLY SETTLED — {open_part}]"
    if status == "Settled":
        return (
            "[POP RULE — "
            + " — ".join(["SETTLED"] + [b for b in (authority, effective) if b])
            + "]"
        )
    if status == "Proposed":
        return "[PROPOSED POP RULE — NOT APPROVED]"
    if status == "Historical":
        return "[HISTORICAL POP RULE — NO LONGER IN FORCE]"
    return "[UNKNOWN — POP HAS NOT DECIDED THIS]"


def passages(topic: Topic, commit: str) -> list[tuple[str, dict[str, Any]]]:
    """(text, locator) per stored passage of a topic."""
    out: list[tuple[str, dict[str, Any]]] = []
    for sec in topic.sections:
        link = permalink(commit, topic.path, sec.anchor)
        header = (
            f"POP Business Logic Library — {' › '.join(sec.heading_path)}\n"
            f"Rule status: {f'Partly settled — {sec.open_part}' if sec.open_part else sec.status}"
            + (f". Authority: {sec.authority}" if sec.authority else "")
            + (f". Effective: {sec.effective_date}" if sec.effective_date else "")
            + f".\nRule link: {link}\n\n"
        )
        for part in _split(plain(sec.text)):
            out.append(
                (
                    header + part,
                    {
                        "origin": ORIGIN,
                        "kind": "policy",
                        "rule_status": sec.status,
                        "open_part": sec.open_part,
                        "authority": sec.authority,
                        "effective_date": sec.effective_date,
                        "topic": topic.path,
                        "heading_path": sec.heading_path,
                        "commit_sha": commit,
                        "library_commit": commit,
                        "permalink": link,
                    },
                )
            )
    return out


def rule_tag(locator: Any) -> str | None:
    """Answer-context label for a policy passage, else None."""
    if not isinstance(locator, dict) or locator.get("origin") != ORIGIN:
        return None
    return status_label(
        str(locator.get("rule_status") or "Unknown"),
        locator.get("authority"),
        locator.get("effective_date"),
        open_part=str(locator.get("open_part") or ""),
    )


# ---- GitHub (public repository, unauthenticated) --------------------------


def fetch_library(client: httpx.Client) -> tuple[str, str | None, dict[str, str]]:
    """(commit sha, commit date, {path: markdown}) at the current ``main``."""
    c = client.get(f"https://api.github.com/repos/{REPO}/commits/main")
    c.raise_for_status()
    body = c.json()
    commit = body["sha"]
    committed = (body.get("commit") or {}).get("committer", {}).get("date")
    listing = client.get(
        f"https://api.github.com/repos/{REPO}/contents/{FOLDER}", params={"ref": commit}
    )
    listing.raise_for_status()
    files: dict[str, str] = {}
    for entry in listing.json():
        name = str(entry.get("name", ""))
        if entry.get("type") != "file" or not name.endswith(".md"):
            continue
        if name in SKIP_FILES or name.startswith(SKIP_PREFIXES):
            continue
        raw = client.get(
            f"https://raw.githubusercontent.com/{REPO}/{commit}/{FOLDER}/{name}"
        )
        raw.raise_for_status()
        files[f"{FOLDER}/{name}"] = raw.text
    return commit, committed, files


# ---- storage ---------------------------------------------------------------


def library_commit(conn: Any) -> str | None:
    row = conn.execute(
        "SELECT c.locator->>'library_commit' FROM cmap.chunk c "
        "JOIN cmap.source s ON s.id = c.source_id "
        "WHERE s.origin = %s AND s.retracted_at IS NULL LIMIT 1",
        (ORIGIN,),
    ).fetchone()
    return row[0] if row else None


def _digest(path: str, md: str) -> str:
    # Identical files at different paths have different rule permalinks.
    return hashlib.sha256(
        f"parser:{PARSER_VERSION}\n{path}\0".encode() + md.encode()
    ).hexdigest()


def store_topic(
    conn: Any, topic: Topic, md: str, commit: str, committed: str | None
) -> str:
    """Store a topic and return the sync outcome."""
    data = md.encode()
    digest = _digest(topic.path, md)
    live = conn.execute(
        "SELECT id::text, sha256 FROM cmap.source WHERE origin = %s AND external_ref = %s "
        "AND retracted_at IS NULL",
        (ORIGIN, topic.path),
    ).fetchall()
    if any(sha == digest for _sid, sha in live):
        return "unchanged"
    from brain.intake.retract import retract_or_delete_source_data  # noqa: PLC0415

    if live:
        retract_or_delete_source_data(conn, [sid for sid, _sha in live])
    # sha256 is unique: a retracted copy of these exact bytes (a topic that
    # came back) is removed so the new row can be inserted.
    conn.execute(
        "DELETE FROM cmap.source WHERE sha256 = %s AND origin = %s AND retracted_at IS NOT NULL",
        (digest, ORIGIN),
    )
    source_id = conn.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
        "external_ref, read_state, ingest_tier, map_eligible, source_role, authority_tier, "
        "effective_date, date_origin) "
        "VALUES ('text', %s, %s, %s, %s, %s, %s, 'read', 'full', false, "
        "'ideal_policy', 'standard', %s, 'file_metadata') RETURNING id::text",
        (
            f"POP Business Logic Library — {topic.title}"[:240],
            f"github/{REPO}/{topic.path}",
            digest,
            len(data),
            ORIGIN,
            topic.path,
            str(committed)[:10] if committed else None,
        ),
    ).fetchone()[0]
    for ordinal, (text, locator) in enumerate(passages(topic, commit)):
        conn.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, %s, %s, %s, %s)",
            (source_id, ordinal, Json(locator), text, max(1, len(text) // 4)),
        )
    return "versioned" if live else "created"


def retract_removed(conn: Any, present: set[str]) -> int:
    rows = conn.execute(
        "SELECT id::text, external_ref FROM cmap.source WHERE origin = %s "
        "AND retracted_at IS NULL",
        (ORIGIN,),
    ).fetchall()
    gone = [sid for sid, ref in rows if ref not in present]
    if gone:
        from brain.intake.retract import retract_or_delete_source_data  # noqa: PLC0415

        retract_or_delete_source_data(conn, gone)
    return len(gone)


def mark_commit(conn: Any, commit: str) -> None:
    conn.execute(
        "UPDATE cmap.chunk c SET locator = jsonb_set(c.locator, '{library_commit}', "
        "to_jsonb(%s::text)) FROM cmap.source s WHERE s.id = c.source_id "
        "AND s.origin = %s AND s.retracted_at IS NULL "
        "AND c.locator->>'library_commit' IS DISTINCT FROM %s",
        (commit, ORIGIN, commit),
    )


_UNEMBEDDED = (
    "SELECT c.id::text, c.text FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
    "WHERE s.origin = %s AND s.retracted_at IS NULL AND c.embedding IS NULL"
)


def texts_to_embed(
    conn: Any, commit: str, files: dict[str, str], *, force: bool = False
) -> list[str]:
    """The passage texts ``sync`` will leave without a vector. Reads only."""
    texts = [str(text) for _id, text in conn.execute(_UNEMBEDDED, (ORIGIN,)).fetchall()]
    if force or library_commit(conn) != f"{commit}@{PARSER_VERSION}":
        live = set(
            conn.execute(
                "SELECT external_ref, sha256 FROM cmap.source WHERE origin = %s "
                "AND retracted_at IS NULL",
                (ORIGIN,),
            ).fetchall()
        )
        for path, md in sorted(files.items()):
            if (path, _digest(path, md)) not in live:
                topic = parse_topic(path, md)
                texts.extend(text for text, _locator in passages(topic, commit))
    return list(dict.fromkeys(texts))


def sync(
    conn: Any,
    commit: str,
    committed: str | None,
    files: dict[str, str],
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Apply one library snapshot. Caller writes vectors for ``result['todo']``, then commits."""
    result: dict[str, Any] = {
        "commit": commit,
        "topics": len(files),
        "created": 0,
        "versioned": 0,
        "unchanged": 0,
        "retracted": 0,
        "skipped": False,
        "todo": [],
    }
    # Rules are process policy, not operational records: never 'rag_only'
    # (that tier is ranked last and left out of the open retrieval arm).
    conn.execute(
        "UPDATE cmap.source SET ingest_tier = 'full' WHERE origin = %s AND ingest_tier <> 'full'",
        (ORIGIN,),
    )
    if not force and library_commit(conn) == f"{commit}@{PARSER_VERSION}":
        result["skipped"] = True
    else:
        for path, md in sorted(files.items()):
            outcome = store_topic(conn, parse_topic(path, md), md, commit, committed)
            result[outcome] += 1
        result["retracted"] = retract_removed(conn, set(files))
        mark_commit(conn, f"{commit}@{PARSER_VERSION}")
    # Also on a skipped snapshot: the terms may not have been read from it yet.
    result["glossary"] = sync_page(conn, files[PAGE]) if PAGE in files else None
    # Recover unfinished batches even on a skipped snapshot.
    result["todo"] = conn.execute(_UNEMBEDDED, (ORIGIN,)).fetchall()
    return result


def run_business_rules_sync(
    settings: Settings | None = None, *, force: bool = False
) -> dict[str, Any]:
    cfg = settings if settings is not None else get_settings()
    if not cfg.business_rules_sync_enabled:
        return {"enabled": False}
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "oracle-brain"}
    with httpx.Client(timeout=30, headers=headers) as client:
        commit, committed, files = fetch_library(client)
    # #1920: the rules search needs vectors, so they are made first, with no
    # transaction open. Then old passages go out and new ones come in with
    # theirs in one commit. If embedding fails, the old passages stay.
    with get_pool(cfg).connection() as conn:
        texts = texts_to_embed(conn, commit, files, force=force)
    vectors: dict[str, list[float]] = {}
    if texts:
        from brain.embed import embed_texts  # noqa: PLC0415

        vectors = dict(zip(texts, embed_texts(texts, cfg), strict=True))
    with get_pool(cfg).connection() as conn:
        result = sync(conn, commit, committed, files, force=force)
        todo = result.pop("todo")
        if todo:
            from brain.embed import store_vectors  # noqa: PLC0415

            # A text missing here means another run changed the library since
            # it was read: this one stops with nothing changed and runs again.
            store_vectors(
                conn,
                [chunk_id for chunk_id, _text in todo],
                [vectors[text] for _chunk_id, text in todo],
            )
        conn.commit()
    clear_cache()
    result["embedded"] = len(todo)
    return result


def handle_business_rules_sync(job: dict[str, Any]) -> None:
    payload = job.get("payload") or {}
    force = bool(payload.get("force")) if isinstance(payload, dict) else False
    logger.info(
        "business_rules_sync %s: %s",
        job.get("id"),
        run_business_rules_sync(force=force),
    )


def maybe_queue_business_rules_sync(settings: Settings | None = None) -> bool:
    cfg = settings if settings is not None else get_settings()
    if not cfg.business_rules_sync_enabled:
        return False
    with get_pool(cfg).connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'business_rules_sync', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'business_rules_sync' "
            "AND (state IN ('queued', 'running') "
            "OR finished_at > now() - make_interval(secs => %s))) RETURNING id",
            (SYNC_INTERVAL_SECONDS,),
        ).fetchone()
        conn.commit()
    return row is not None
