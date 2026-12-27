"""Free cleaning and thread assembly (plan_pm_message_intake.md step 1.4, issue #607).

Pure functions, no network. Two stages:

1. ``html_to_text`` is format conversion (tags removed, entities decoded,
   mentions kept as their names). Its output is the stored text that quotes
   are checked against; the original stays in ``raw``.
2. Everything after that is DROP-ONLY: whole lines or whole messages are
   removed, never reworded. Every kept line is a byte-identical substring of
   the converted text (proved by tests/test_intake_clean.py).

Signatures and sign-offs are removed only by an exact allowlist of blocks
supplied by the caller (built privately from the managers' real signatures),
never by a loose pattern.
"""

from __future__ import annotations

import hashlib
import html
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from brain.db import NETWORK_LIMITS
from brain.read.chunk import count_tokens

MIN_THREAD_TOKENS = 40

# --- stage 1: format conversion -------------------------------------------

_DROP_ELEMENTS = re.compile(
    r"<(script|style|head|title|template|noscript)\b[^>]*>.*?</\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_HIDDEN = re.compile(
    r"<(\w+)\b[^>]*style\s*=\s*(?:\"[^\"]*display\s*:\s*none[^\"]*\"|'[^']*display\s*:\s*none[^']*')[^>]*>.*?</\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_BREAK = re.compile(r"<\s*(br|/p|/div|/li|/tr|/h[1-6])\b[^>]*>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]*>")
_DATA_URI = re.compile(r"data:[\w/+.-]+;base64,[A-Za-z0-9+/=]+")
_SPACES = re.compile(r"[ \t ]+")


_CLICKUP_PURE_BOILERPLATE = re.compile(
    r"^\s*(?:"
    r"(?:ClickUp(?:\s+Bot)?\s*:\s*)?(?:Automated status sync completed|This task was automatically moved|No response needed from bot)\.?"
    r"|(?:View|Open) in ClickUp"
    r"|Sent from ClickUp"
    r")\s*$",
    re.IGNORECASE,
)


def strip_clickup_boilerplate(text: str) -> tuple[str, int]:
    """Drop-only removal of pure machine boilerplate lines while keeping exceptions intact."""
    kept: list[str] = []
    dropped = 0
    for line in (text or "").splitlines():
        if _CLICKUP_PURE_BOILERPLATE.match(line):
            dropped += 1
            continue
        kept.append(line)
    return "\n".join(kept), dropped


def html_to_text(body: str) -> str:
    """HTML to plain text: one line per block, mentions kept as names.

    Script, style and hidden elements and inline data URIs are removed whole.
    """
    s = _COMMENT.sub("", body or "")
    s = _DROP_ELEMENTS.sub("", s)
    s = _HIDDEN.sub("", s)
    s = _BREAK.sub("\n", s)
    s = _TAG.sub("", s)
    s = html.unescape(s)
    s = _DATA_URI.sub("", s)
    lines = [_SPACES.sub(" ", ln).strip() for ln in s.replace("\r\n", "\n").split("\n")]
    out: list[str] = []
    for ln in lines:
        if ln or (out and out[-1]):
            out.append(ln)
    return "\n".join(out).strip()


# --- stage 2: drop-only rules ----------------------------------------------

_QUOTED = re.compile(r"^\s*>")
# English and Spanish reply headers (the managers' mail mixes both).
_HISTORY_HEADER = re.compile(
    r"^\s*\*?(From|Sent|To|Cc|Subject|Date|De|Para|Enviado|Asunto|Fecha|CC)\*?\s*:",
    re.IGNORECASE,
)
_ON_WROTE = re.compile(r"^\s*(On .{3,200} wrote|El .{3,200} escribi[oó])\s*:\s*$")
_ORIGINAL = re.compile(
    r"^\s*-{2,}\s*(Original Message|Forwarded message)\s*-{2,}\s*$", re.I
)
_SIG_DELIM = "-- "
_DISCLAIMER = re.compile(
    r"(this (e-?mail|message)( and any attachments)? (is|are|may be) "
    r"(confidential|intended solely)|if you (are not|have received this) .{0,40}"
    r"(intended recipient|in error)|please consider the environment before printing)",
    re.IGNORECASE,
)
_TRACKING = re.compile(
    r"(unsubscribe|view (this|it) in your browser|manage (your )?(email )?preferences)",
    re.IGNORECASE,
)
_REACTION = re.compile(r"^[\W_]{0,8}$")
_SECRET = re.compile(
    r"(-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\b(sk|rk|pk)[-_](live|test|proj|or)?[-_]?[A-Za-z0-9_-]{20,}"
    r"|\bgh[pousr]_[A-Za-z0-9]{30,}"
    r"|\bxox[abpr]-[A-Za-z0-9-]{10,}"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"|\b(password|passwd|pwd|passcode|api[ _-]?key|secret|token)\b\s*[:=]\s*(?P<value>\S{4,}))",
    re.IGNORECASE,
)
_NOREPLY = re.compile(
    r"(no[_-]?reply|do[_-]?not[_-]?reply|notifications?@|mailer-daemon"
    r"|postmaster@|bounces?@|microsoftexchange[0-9a-f]{16,})",
    re.I,
)
_MARKETING_SENDER = re.compile(
    r"(newsletter|marketing|promo@|promotions@|offers@|digest@|clickupdates@"
    r"|team@mail\.clickup\.com|microsoftcopilotupdates@"
    r"|informa markets|license global|brand licensing (europe|expo)"
    r"|furniture today|writeclick|rvcf\.com"
    r"|email\.1\.asana\.com|mails\.teamviewer\.com)",
    re.I,
)
_BULK_BODY = re.compile(
    r"(unsubscribe|manage (your )?(email )?preferences|update your preferences"
    r"|view (this|it) in (your )?browser|opt[ -]?out"
    r"|you are receiving this (email|message)|why did i get this"
    r"|add us to your address book|mailing list)",
    re.I,
)
_INTERNAL_DOMAINS = (
    "@popcre.com",
    "@popcreations.com",
    "@spruceline.com",
)
_PROTECTED_PARTNER_DOMAINS = (
    "disney.com",
    "wbd.com",
    "warnerbros.com",
    "nbcuni.com",
    "universalstudios.com",
    "paramount.com",
    "sega.com",
    "segaamerica.com",
    "mymediabox.com",
    "brandcomply.com",
    "designflow.app",
    "lidl.us",
    "walmart.com",
    "target.com",
    "rossstores.com",
    "coldlion.com",
    "boxstoragepro.com",
)
_PORTAL_TEMPLATE_DOMAINS = (
    "designflow.app",
    "disney.com",
    "mymediabox.com",
    "brandcomply.com",
    "mail.gofreight.com",
    "oocllogistics.com",
)
_CAMPAIGN_HEADER_NAMES = frozenset(
    {
        "x-campaign-id",
        "x-mc-user",
        "x-mailgun-variables",
        "x-sg-eid",
        "x-hubspot-email-id",
        "x-sfmc-stack",
        "x-marketoid",
    }
)
_BULK_HEADER_NAMES = frozenset(
    {
        "list-unsubscribe",
        "list-unsubscribe-post",
        "list-id",
        *_CAMPAIGN_HEADER_NAMES,
    }
)
_CALENDAR_SUBJECT = re.compile(
    r"^(Accepted|Declined|Tentative|Canceled|Cancelled|Invitation|Updated invitation):",
    re.I,
)
_OOO_SUBJECT = re.compile(
    r"^(Automatic reply|Auto[- ]?Reply|Out of Office|Respuesta autom[aá]tica)\s*:",
    re.I,
)
_TEAMS_ADD_SUBJECT = re.compile(
    r"^(you (were|have been) added to (a team|the .+ team)|te agregaron a un equipo en microsoft teams)",
    re.I,
)
_TEAMS_ADD_BODY = re.compile(
    r"(added you to the team|te agreg[oó] al equipo|teams\.microsoft\.com/l/team/)",
    re.I,
)
_LOOP_MENTION_SUBJECT = re.compile(r"^mentioned you in\b", re.I)
_LOOP_MENTION_BODY = re.compile(
    r"(mentioned you in a loop component|LoopAppData|\.sharepoint\.com/.+\.loop)",
    re.I,
)
_M365_CONTROLLED_FOOTER = re.compile(
    r"(generated through .+ use of microsoft 365|genera mediante el uso de .+ de microsoft 365)",
    re.I,
)

REMOVED_MARKER = "[message removed]"


def strip_lines(
    text: str, signatures: Iterable[str] = ()
) -> tuple[list[str], dict[str, int]]:
    """Kept lines of one message and a count of dropped lines per rule.

    Drops: quoted history (``>`` lines; everything from an ``On ... wrote:``
    line, an ``Original Message`` rule, or a ``From:`` header block onward),
    everything after a ``-- `` signature delimiter, exact allowlisted
    signature blocks, legal disclaimers and tracking boilerplate.
    """
    lines = text.split("\n")
    dropped: dict[str, int] = {}

    def drop(rule: str, n: int = 1) -> None:
        dropped[rule] = dropped.get(rule, 0) + n

    # Cut points: the first line where history or a signature begins.
    cut = len(lines)
    for i, ln in enumerate(lines):
        if ln == _SIG_DELIM or ln.rstrip() == "--":
            cut, rule = i, "signature"
            break
        if _ON_WROTE.match(ln) or _ORIGINAL.match(ln):
            cut, rule = i, "quoted_history"
            break
        if (
            _HISTORY_HEADER.match(ln)
            and i + 1 < len(lines)
            and _HISTORY_HEADER.match(lines[i + 1])
        ):
            cut, rule = i, "quoted_history"
            break
    if cut < len(lines):
        drop(rule, len(lines) - cut)
    lines = lines[:cut]

    keep = [True] * len(lines)
    for block in signatures:
        blines = block.split("\n")
        n = len(blines)
        if not n or not block.strip():
            continue
        for i in range(len(lines) - n + 1):
            if all(keep[i + k] for k in range(n)) and lines[i : i + n] == blines:
                for k in range(n):
                    keep[i + k] = False
                drop("signature", n)
    for i, ln in enumerate(lines):
        if not keep[i]:
            continue
        if _QUOTED.match(ln):
            keep[i] = False
            drop("quoted_history")
        elif _DISCLAIMER.search(ln):
            keep[i] = False
            drop("disclaimer")
        elif _TRACKING.search(ln):
            keep[i] = False
            drop("tracking")
    kept = [ln for ln, k in zip(lines, keep, strict=True) if k]
    while kept and not kept[-1].strip():
        kept.pop()
    while kept and not kept[0].strip():
        kept.pop(0)
    return kept, dropped


def credential_values(text: str) -> set[str]:
    """Values caught by the local screen, without their labels."""
    return {m["value"] or m.group() for m in _SECRET.finditer(text)}


def is_secret(text: str) -> bool:
    return bool(_SECRET.search(text))


def _sender_fields(item: dict[str, Any]) -> tuple[str, str]:
    raw = item.get("raw") or {}
    from_ea = (raw.get("from") or {}).get("emailAddress") or {}
    sender_ea = (raw.get("sender") or {}).get("emailAddress") or {}
    address = str(
        from_ea.get("address")
        or sender_ea.get("address")
        or item.get("author_ref")
        or ""
    ).strip()
    name = str(from_ea.get("name") or sender_ea.get("name") or "").strip()
    return address, name


def _is_internal_human(address: str) -> bool:
    low = address.lower()
    if not low or _NOREPLY.search(low):
        return False
    return any(low.endswith(dom) for dom in _INTERNAL_DOMAINS)


def sender_domain(address: str) -> str:
    """Lowercase domain part of an email address, else empty string."""
    addr = (address or "").strip().lower()
    if "@" not in addr:
        return ""
    return addr.rsplit("@", 1)[1].strip("> ")


def _domain_matches(domain: str, candidates: tuple[str, ...]) -> bool:
    if not domain:
        return False
    return any(domain == cand or domain.endswith("." + cand) for cand in candidates)


def is_protected_partner_domain(address: str) -> bool:
    """True when sender belongs to a known licensor, portal, or key retailer domain."""
    return _domain_matches(sender_domain(address), _PROTECTED_PARTNER_DOMAINS)


def portal_template_domain(domains: Iterable[str]) -> str | None:
    """Return the first matching high-volume portal/logistics template domain."""
    for raw in domains:
        dom = (raw or "").strip().lower()
        for portal in _PORTAL_TEMPLATE_DOMAINS:
            if dom == portal or dom.endswith("." + portal):
                return portal
    return None


def is_notification(item: dict[str, Any]) -> bool:
    """Automated notices: no-reply senders, calendar/OOO traffic, M365 alerts."""
    raw = item.get("raw") or {}
    address, _name = _sender_fields(item)
    if address and _NOREPLY.search(address):
        return True
    if raw.get("meetingMessageType") not in (None, "none"):
        return True
    if str(raw.get("@odata.type", "")).endswith("eventMessage"):
        return True
    subject = str(raw.get("subject") or "").strip()
    if _CALENDAR_SUBJECT.match(subject) or _OOO_SUBJECT.match(subject):
        return True
    if raw.get("messageType") not in (None, "message"):
        return True  # Teams system events
    if (raw.get("from") or {}).get("application"):
        return True
    text = item.get("body_text") or ""
    # Ruling #3: automated Microsoft Teams team-add emails carry M365 boilerplate only.
    if _TEAMS_ADD_SUBJECT.match(subject) and (
        _TEAMS_ADD_BODY.search(text) or _M365_CONTROLLED_FOOTER.search(text)
    ):
        return True
    # Ruling #13: automated Microsoft Loop / SharePoint @mention emails carry links only.
    if _LOOP_MENTION_SUBJECT.match(subject) and _LOOP_MENTION_BODY.search(text):
        return True
    return False


def is_bulk_marketing(item: dict[str, Any]) -> bool:
    """Mass-marketing emails, newsletters, and mailing-list blasts.

    Uses RFC headers when collected (``List-Unsubscribe``, ``List-Id``,
    ``Precedence: bulk|list|junk``, ``Auto-Submitted``), bulk sender patterns,
    and external unsubscribe/newsletter footers so marketing blasts are dropped
    whole instead of having only their footer line stripped. Known licensor,
    portal, and active retailer domains are protected from footer/unsubscribe
    false positives.
    """
    raw = item.get("raw") or {}
    address, name = _sender_fields(item)
    if _is_internal_human(address):
        return False
    headers = [
        (
            str(hdr.get("name") or "").strip().lower(),
            str(hdr.get("value") or "").strip().lower(),
        )
        for hdr in (raw.get("internetMessageHeaders") or ())
        if isinstance(hdr, dict)
    ]
    if any(hname in _CAMPAIGN_HEADER_NAMES for hname, _hval in headers):
        return True
    if (address and _MARKETING_SENDER.search(address)) or (
        name and _MARKETING_SENDER.search(name)
    ):
        return True
    if is_protected_partner_domain(address):
        return False
    for hname, hval in headers:
        if hname in _BULK_HEADER_NAMES:
            return True
        if hname == "precedence" and hval in {"bulk", "list", "junk"}:
            return True
        if hname == "auto-submitted" and hval.startswith(
            ("auto-generated", "auto-replied")
        ):
            return True
    text = item.get("body_text") or ""
    is_email = (
        item.get("origin") == "email"
        or bool(address)
        or bool(name)
        or "subject" in raw
        or "internetMessageId" in raw
    )
    return bool(is_email and text and _BULK_BODY.search(text))


@dataclass
class Cleaned:
    """One message after cleaning. ``text`` is None when the whole message drops."""

    item: dict[str, Any]
    text: str | None
    drop_reason: str | None = None
    lines_dropped: dict[str, int] = field(default_factory=dict)


MIN_REPEAT_CHARS = 30  # shorter lines ("Thanks", "Hi all") are never deduplicated


def _drop_repeated(
    kept: list[str], seen_lines: set[str], dropped: dict[str, int]
) -> list[str]:
    """Drop lines an earlier message of the same chain already said (whole lines only).

    Email replies carry the whole earlier chain; keeping each line only where
    it first appeared keeps one copy of every word, with its real author and
    time. Lines under MIN_REPEAT_CHARS are left alone.
    """
    out: list[str] = []
    for ln in kept:
        key = ln.strip()
        if len(key) >= MIN_REPEAT_CHARS and key in seen_lines:
            dropped["repeated_line"] = dropped.get("repeated_line", 0) + 1
            continue
        out.append(ln)
    seen_lines.update(ln.strip() for ln in out if len(ln.strip()) >= MIN_REPEAT_CHARS)
    return out


def clean_item(
    item: dict[str, Any],
    seen: set[str],
    signatures: Iterable[str] = (),
    seen_lines: set[str] | None = None,
) -> Cleaned:
    """Clean one message. ``item['body_text']`` must already be converted text.

    ``seen`` holds content hashes of earlier kept messages (exact duplicates drop).
    ``seen_lines``, when given, holds long lines earlier messages of the same
    chain already kept; repeats of them are dropped.
    """
    text = item.get("body_text") or ""
    if is_secret(text):
        return Cleaned(item, None, "secret")
    if is_notification(item):
        return Cleaned(item, None, "notification")
    if is_bulk_marketing(item):
        return Cleaned(item, None, "marketing")
    # Keep the reply separate for citations. Its history can be the only evidence.
    raw = item.get("raw") or {}
    kept, dropped = strip_lines(text, signatures)
    if seen_lines is not None and isinstance(raw.get("body"), dict):
        from brain.intake.screen import contains_secret

        if contains_secret(text, raw):
            return Cleaned(item, None, "secret")
        evidence, _ = thread_evidence([item])[0]
        if evidence != text:
            return Cleaned(item, "\n".join(kept), None, dropped)
    if seen_lines is not None:
        kept = _drop_repeated(kept, seen_lines, dropped)
        while kept and not kept[-1].strip():
            kept.pop()
    body = "\n".join(kept)
    if not body.strip():
        return Cleaned(item, None, "empty", dropped)
    if _REACTION.match(body.strip()):
        return Cleaned(item, None, "reaction", dropped)
    h = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if h in seen:
        return Cleaned(item, None, "duplicate", dropped)
    seen.add(h)
    return Cleaned(item, body, None, dropped)


@dataclass
class AssembledThread:
    thread_key: str
    messages: list[Cleaned]
    tokens: int
    drop_reason: str | None  # 'too_short' or None


_REPLY_PREFIX = re.compile(r"^\s*((re|fw|fwd|aw)\s*:\s*)+", re.IGNORECASE)


def subject_chain(item: dict[str, Any]) -> str | None:
    """Chain key for email line dedupe: the subject without Re:/Fw: prefixes."""
    subject = (item.get("raw") or {}).get("subject")
    if not subject:
        return None
    return _REPLY_PREFIX.sub("", subject).strip().lower() or None


def assemble(
    items: list[dict[str, Any]],
    signatures: Iterable[str] = (),
    chain_of: Any = None,
) -> list[AssembledThread]:
    """Group cleaned items by ``thread_key`` in the order given (oldest first).

    Thread boundaries were set by the collectors (ClickUp: task; Teams: chat
    and four-hour silence; email: conversationId). A thread whose kept text is
    under MIN_THREAD_TOKENS is marked ``too_short``; it is never merged into a
    neighbour.

    ``chain_of(item)``, when given, names the chain an item belongs to (email:
    ``subject_chain``); inside a chain, long lines repeated from an earlier
    message are dropped. Items must then be in time order across threads.
    """
    sigs = tuple(signatures)
    seen: set[str] = set()
    chains: dict[str, set[str]] = {}
    by_key: dict[str, list[Cleaned]] = {}
    for it in items:
        lines = None
        if chain_of is not None:
            lines = chains.setdefault(
                chain_of(it) or f"thread:{it['thread_key']}", set()
            )
        by_key.setdefault(it["thread_key"], []).append(
            clean_item(it, seen, sigs, lines)
        )
    out: list[AssembledThread] = []
    for key, msgs in by_key.items():
        texts = [m.text for m in msgs if m.text is not None]
        restored = False
        if chain_of is subject_chain:
            rows = [
                {**m.item, "body_text": m.text}
                for m in msgs if m.text is not None
            ]
            evidence = [text for text, _ in thread_evidence(rows)]
            restored = evidence != texts
            texts = evidence
        tokens = sum(count_tokens(text) for text in texts if text)
        has_structured_fields = any(
            m.text and ("\nField [" in m.text or m.text.startswith("Field ["))
            for m in msgs
        )
        drop_reason = (
            None
            if restored or has_structured_fields or tokens >= MIN_THREAD_TOKENS
            else "too_short"
        )
        out.append(AssembledThread(key, msgs, tokens, drop_reason))
    return out


def apply(
    conn: Any,
    origin: str,
    signatures: Iterable[str] = (),
    thread_keys: Iterable[str] | None = None,
    page: int = 200,
) -> dict[str, int]:
    """Clean staged items of one origin in place; return counts per drop reason.

    B2: ``thread_keys`` limits the work to the changed threads, cleaned in
    bounded pages of ``page`` threads with a commit after each page (a
    restart repeats at most one page; every write is idempotent). Without it,
    every staged item of the origin is cleaned in one pass, as before.

    Kept items get their cleaned text in ``body_text``; dropped items get a
    ``drop_reason``. A secret item has ``body_text`` and ``raw`` blanked.
    Threads under the floor become verdict ``dropped`` with gate_scores
    ``{"rule": "too_short"}``. Re-running is harmless.
    """
    counts: dict[str, int] = {}
    sigs = tuple(signatures)
    if thread_keys is None:
        _apply_page(conn, origin, sigs, None, counts)
    else:
        keys = sorted(set(thread_keys))
        page = max(1, page)
        for i in range(0, len(keys), page):
            _apply_page(conn, origin, sigs, keys[i : i + page], counts)
    return counts


def _apply_page(
    conn: Any,
    origin: str,
    signatures: tuple[str, ...],
    keys: list[str] | None,
    counts: dict[str, int],
) -> None:
    with conn.cursor() as cur:
        scope = "" if keys is None else " AND thread_key = ANY(%s)"
        cur.execute(
            "SELECT id, thread_key, body_text, raw FROM cmap.intake_item "
            "WHERE origin = %s AND drop_reason IS NULL" + scope + " ORDER BY sent_at, id",
            (origin,) if keys is None else (origin, keys),
        )
        rows = [
            {"id": r[0], "thread_key": r[1], "body_text": r[2], "raw": r[3]}
            for r in cur.fetchall()
        ]
        chain = subject_chain if origin == "email" else None
        # A different conversation cannot stand in for this thread's evidence.
        # Keep duplicate state local to a whole thread, independent of paging.
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            grouped.setdefault(row["thread_key"], []).append(row)
        for group in grouped.values():
            (th,) = assemble(group, signatures, chain)
            for m in th.messages:
                if m.drop_reason == "secret":
                    cur.execute(
                        "UPDATE cmap.intake_item SET drop_reason = 'secret', body_text = '', "
                        "raw = '{}'::jsonb WHERE id = %s",
                        (m.item["id"],),
                    )
                elif m.drop_reason:
                    cur.execute(
                        "UPDATE cmap.intake_item SET drop_reason = %s WHERE id = %s",
                        (m.drop_reason, m.item["id"]),
                    )
                elif m.text != m.item["body_text"]:
                    cur.execute(
                        "UPDATE cmap.intake_item SET body_text = %s, content_hash = %s WHERE id = %s",
                        (
                            m.text,
                            hashlib.sha256(m.text.encode()).hexdigest(),
                            m.item["id"],
                        ),
                    )
                key = m.drop_reason or "kept"
                counts[key] = counts.get(key, 0) + 1
            if th.drop_reason:
                counts["too_short_thread"] = counts.get("too_short_thread", 0) + 1
                cur.execute(
                    "UPDATE cmap.intake_thread SET verdict = 'dropped', "
                    'gate_scores = \'{"rule": "too_short"}\'::jsonb, token_count = %s, '
                    "updated_at = now() WHERE origin = %s AND thread_key = %s AND verdict = 'pending'",
                    (th.tokens, origin, th.thread_key),
                )
            else:
                cur.execute(
                    "UPDATE cmap.intake_thread SET token_count = %s, "
                    "verdict = CASE WHEN verdict = 'dropped' AND gate_scores->>'rule' = 'too_short' "
                    "THEN 'pending' ELSE verdict END, "
                    "gate_scores = CASE WHEN verdict = 'dropped' AND gate_scores->>'rule' = 'too_short' "
                    "THEN '{}'::jsonb ELSE gate_scores END, "
                    "updated_at = now() WHERE origin = %s AND thread_key = %s",
                    (th.tokens, origin, th.thread_key),
                )
    conn.commit()


# --- B2: full-body capture and per-change quote cleaning (#768) ---------------

CLEANER_VERSION = "b2-quotes-4"
MAX_BODY_CHARS = 200_000  # bounded capture; larger bodies keep a visible gap


def capture_body(m: dict[str, Any]) -> None:
    """Bound and normalize a provider message's full ``body`` in place.

    ``uniqueBody`` stays the message's own text (its identity hash never
    changes). The full body is kept beside it only when it adds something;
    HTML is converted to text and an oversized body is cut with a visible
    ``capture_gap`` so the gap is never silent.
    """
    body = m.get("body")
    if not isinstance(body, dict):
        return
    full = str(body.get("content") or "")
    if str(body.get("contentType") or "").lower() == "html":
        full = html_to_text(full)
    full = full.replace("\r\n", "\n").strip()
    unique = (
        ((m.get("uniqueBody") or {}).get("content") or "").replace("\r\n", "\n").strip()
    )
    if not full or full == unique:
        m.pop("body", None)
        return
    if len(full) > MAX_BODY_CHARS:
        m["capture_gap"] = {"reason": "oversize", "chars": len(full)}
        full = full[:MAX_BODY_CHARS]
    m["body"] = {"contentType": "text", "content": full}


def _norm(line: str) -> str:
    return " ".join(line.lstrip("> \t").split()).lower()


def _segments(tail: str) -> list[tuple[int, int]]:
    """Offsets of quoted segments: each starts at a history header line."""
    starts = [0]
    pos = 0
    lines = tail.split("\n")
    for i, ln in enumerate(lines):
        if i and not _is_header(lines[i - 1]) and (
            _ON_WROTE.match(ln)
            or _ORIGINAL.match(ln)
            or (
                _HISTORY_HEADER.match(ln)
                and i + 1 < len(lines)
                and _HISTORY_HEADER.match(lines[i + 1])
            )
        ):
            starts.append(pos)
        pos += len(ln) + 1
    ends = starts[1:] + [len(tail)]
    return [(a, b) for a, b in zip(starts, ends, strict=True) if tail[a:b].strip()]


def _is_header(line: str) -> bool:
    return bool(
        _ON_WROTE.match(line) or _ORIGINAL.match(line) or _HISTORY_HEADER.match(line)
    )


# Whole lines that never carry a decision: image tags, bare links, banners,
# separators and lone contact details. Full-line matches only.
_NOISE_LINE = re.compile(
    r"(?:\[(?:cid|image)[^\]]*\]|<?(?:https?|mailto):\S+>?|[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
    r"|[_=*~|-]{3,}|zjqc\w+|.*\bexternal (?:sender|email)\b.*(?:caution|abuse|suspicious).*"
    r"|external: report suspicious.*"
    r"|(?:mobile|office|direct|tel|phone|fax|cell|c|m|o)\s*[:.]\s*\+?[\d ()./-]{7,}"
    r"|(?:收件人|抄送|主题)\s*[:：].*"
    r"|\[(?:https?|图像)[^\]]*\]"
    r"|(?:\*\*\s*)?(?:caution\b.{0,3}(?:this )?e-?mail|external e-?mail\b|this e-?mail (?:originated|was sent) from).*"
    r"|.*\bsent from an external source\b.*|this message may contain confidential.*)",
    re.IGNORECASE,
)
# Greetings and sign-offs stay beside new text but never make a block new.
_COURTESY = re.compile(
    r"(?:(?:hi|hello|hey|dear)(?:\s+(?:&\s+)?[^\s,.!?:]+){0,2}\s*[,:!]?"
    r"|(?:(?:best|kind|warm)\s+)?(?:regards|wishes)[,.!]?|(?:best|thanks|thank you|sincerely)[,.!]?)",
    re.IGNORECASE,
)
_LINK = re.compile(r"<mailto:[^<>]*(?:<[^<>]*>)?>|<(https?://[^<>\s]+)>")
_RECIPIENT_HEADER = re.compile(r"^\*?(to|cc|subject|para|asunto)\*?\s*:", re.IGNORECASE)
# Held lines shorter than this stay beside new text: a repeated "Yes" or
# "Approved" may answer something different each time.
_SHORT_LINE = 25


def _visible(line: str, offset: int) -> tuple[str, list[tuple[int, int]]]:
    """Return visible text and its exact source slices around omitted markup."""
    pieces: list[tuple[int, int]] = []
    pos = 0
    for match in _LINK.finditer(line):
        if match[1] and match[1] not in line[: match.start()]:
            continue
        pieces.append((pos, match.start()))
        pos = match.end()
    pieces.append((pos, len(line)))
    # Trim only the outer whitespace of the assembled line.
    first = next(
        (b - len(line[a:b].lstrip()) for a, b in pieces if line[a:b].strip()),
        len(line),
    )
    last = next(
        (a + len(line[a:b].rstrip()) for a, b in reversed(pieces) if line[a:b].strip()),
        0,
    )
    pieces = [(max(a, first), min(b, last)) for a, b in pieces if a < last and b > first]
    return "".join(line[a:b] for a, b in pieces), [
        (offset + a, offset + b) for a, b in pieces if a < b
    ]


def thread_evidence(rows: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any] | None]]:
    """Per message: its evidence text and a derived-span record (or None).

    Suppress a quote only with a matching source. Offsets refer to UTF-8 bytes.
    """
    holders: dict[str, set[int]] = {}
    senders: dict[int, set[str]] = {}
    for index, r in enumerate(rows):
        if r.get("drop_reason") is None:
            senders[index] = {
                v.lower() for v in _sender_fields({"raw": r.get("raw")}) if v
            }
            for n in map(_norm, (r.get("body_text") or "").split("\n")):
                if n:
                    holders.setdefault(n, set()).add(index)
    out: list[tuple[str, dict[str, Any] | None]] = []
    for index, r in enumerate(rows):
        base = r.get("body_text") or ""
        raw = r.get("raw") or {}
        full = str((raw.get("body") or {}).get("content") or "")
        if not full or r.get("drop_reason") is not None:
            out.append((base, None))
            continue
        reply = (raw.get("uniqueBody") or {}).get("content") or base
        reply = reply.replace("\r\n", "\n").strip()
        idx = full.find(reply) if reply else -1
        regions = [(0, idx), (idx + len(reply), len(full))] if idx >= 0 else [(0, len(full))]
        spans: list[dict[str, Any]] = []
        kept: list[str] = []
        for start, end in regions:
            for a, b in _segments(full[start:end]):
                text, parts = _new_text(
                    full[start + a : start + b], start + a, holders, senders, index
                )
                spans.extend(parts)
                if text:
                    kept.append(text)
        # Spans are ordered and disjoint. Encode each slice only once.
        cursor = byte_pos = 0
        for span in spans:
            for key in ("start", "end"):
                pos = span[key]
                byte_pos += len(full[cursor:pos].encode())
                span[key] = byte_pos
                cursor = pos
        text = base
        if kept:
            text = "\n\n".join([base, *kept]).strip() if base else "\n\n".join(kept)
        record = {
            "rule": CLEANER_VERSION,
            "original_sha256": hashlib.sha256(full.encode("utf-8")).hexdigest(),
            "spans": spans,
        }
        if raw.get("capture_gap"):
            record["gap"] = raw["capture_gap"]
        out.append((text, record))
    return out


def _new_text(
    segment: str,
    offset: int,
    holders: dict[str, set[int]],
    senders: dict[int, set[str]],
    index: int,
) -> tuple[str, list[dict[str, Any]]]:
    """Match lines against one original message or one earlier quoted block."""
    pos = offset
    sender = ""
    headers = []
    lines = []
    content: set[str] = set()
    for line in segment.split("\n"):
        start = pos
        pos += len(line) + 1
        n = _norm(line)
        if not n:
            continue
        shown, ranges = _visible(line, start)
        bare = shown.lstrip("> \t")
        if _is_header(line):
            headers.append(n)
        if (
            not bare
            or _NOISE_LINE.fullmatch(bare)
            or _DISCLAIMER.search(bare)
            or _RECIPIENT_HEADER.match(bare)
        ):
            lines.append((start, pos - 1, "", [], ""))
            continue
        if _is_header(line):
            head = bare.lower().lstrip("*")
            from_header = head.startswith(("from", "de:", "de*"))
            if from_header or _ON_WROTE.match(line):
                sender = head.split(":", 1)[-1].strip(" *") if from_header else head
                address = re.search(r"<(?:mailto:)?([^<>\s]+@[^<>\s]+)>", line, re.I)
                if address:
                    sender = address[1].lower()
        key = "" if _is_header(line) or _COURTESY.fullmatch(bare) else n
        if key:
            content.add(key)
        lines.append((start, pos - 1, shown, ranges, key))

    context = "\n".join(headers)
    # Negative ids refer to earlier quote blocks, qualified by their headers.
    def compatible(source: int, line: str) -> bool:
        if source < 0:
            return context in senders[source]
        return not sender or sender in senders[source] or (
            not senders[source] and len(line) >= _SHORT_LINE
        )

    matches = {
        n: {
            source for source in holders.get(n, ())
            if source != index and compatible(source, n)
        }
        for n in content
    }
    held = {n for n, sources in matches.items() if sources}
    # A patchwork of unrelated originals proves nothing about this block.
    if held and not set.intersection(*(matches[n] for n in held)):
        held.clear()
    if held == content:
        reason = "accessible_original" if held else "boilerplate"
        return "", [{"start": offset, "end": offset + len(segment), "reason": reason}]

    source = -len(senders) - 1
    senders[source] = {context}
    spans: list[dict[str, Any]] = []
    keep: list[str] = []
    seen: set[str] = set()
    for start, end, shown, ranges, key in lines:
        if not shown:
            spans.append({"start": start, "end": end, "reason": "boilerplate"})
            continue
        if len(key) >= _SHORT_LINE and (key in held or key in seen):
            spans.append({"start": start, "end": end, "reason": "accessible_original"})
            continue
        if key:
            seen.add(key)
            holders.setdefault(key, set()).add(source)
        keep.append(shown)
        spans.extend(
            {"start": a, "end": b, "reason": "no_accessible_original"}
            for a, b in ranges
        )
    return "\n".join(keep), spans


def load_signatures(path: str | None) -> list[str]:
    """Signature blocks from the private allowlist file (JSON list of strings)."""
    if not path:
        return []
    import json

    with open(path, encoding="utf-8") as f:
        blocks = json.load(f)
    return [b for b in blocks if isinstance(b, str) and b.strip()]


def main(argv: list[str] | None = None) -> None:
    """``python -m brain.intake.clean --origin email`` - clean staged rows; print counts."""
    import argparse
    import os

    import psycopg

    from brain.config import get_settings

    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--origin", required=True, choices=["clickup", "teams_chat", "email"]
    )
    a = ap.parse_args(argv)
    sigs = load_signatures(os.environ.get("BRAIN_INTAKE_SIGNATURES_FILE"))
    with psycopg.connect(get_settings().database_url, **NETWORK_LIMITS) as conn:
        counts = apply(conn, a.origin, sigs)
    print(f"# cleaned {a.origin} (signature blocks {len(sigs)})")
    for k, v in sorted(counts.items()):
        print(f"  {k}: {v}")


if __name__ == "__main__":
    main()
