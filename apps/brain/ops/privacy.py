# mypy: disallow_any_generics, disallow_subclassing_any, disallow_untyped_calls
# mypy: disallow_untyped_defs, disallow_incomplete_defs, check_untyped_defs, disallow_untyped_decorators
# mypy: warn_redundant_casts, warn_unused_ignores, warn_return_any, no_implicit_reexport
# mypy: strict_equality, extra_checks, allow_redefinition
"""Check every operational citation on the final response snapshot."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from psycopg import Connection
from psycopg.rows import TupleRow

type Json = None | bool | int | float | str | list[Json] | dict[str, Json]
type Reference = tuple[bool, int]  # (span reference, identifier)

_IDS = ("ops_evidence_id", "evidence_id", "evidence_span_id")
_COLLECTIONS = ("ops_citations", "ops_evidence")
_DERIVED_FIELDS = frozenset({"answer", "finding", "claim", "established"})
_ORIGINS = frozenset(
    {
        "mail",
        "teams_chat",
        "teams_file",
        "clickup_private_task",
        "clickup_private_file",
        "clickup_doc_restricted",
        "uploaded_file_restricted",
        "workspace_doc",
        "business_rule",
        "clickup_public_task",
        "system_record",
    }
)
_RAW_FIELDS = frozenset(
    {
        "quote",
        "quotes",
        "raw_text",
        "body",
        "body_text",
        "span_text",
        "text",
        "subject",
        "title",
        "sender_email",
        "from_address",
        "filename",
        "sender",
        "original_filename",
        "source_title",
        "url",
        "link",
        "raw",
        "raw_meta",
        "excerpt",
        "snippet",
    }
)


class EvidenceWithheld(RuntimeError):
    """A response has evidence whose current publishability cannot be established."""


@dataclass(frozen=True)
class Access:
    evidence_id: int
    raw_display_allowed: bool


def current_ops_rights_version(conn: Connection[TupleRow]) -> int | None:
    """Legacy deployments may have no operational schema yet."""
    if conn.execute("SELECT to_regclass('ops.privacy_state') IS NULL").fetchone() == (
        True,
    ):
        return None
    row = conn.execute(
        "SELECT rights_version FROM ops.privacy_state WHERE singleton"
    ).fetchone()
    if row is None:
        raise EvidenceWithheld("operational rights version missing")
    return int(row[0])


def _check(
    conn: Connection[TupleRow],
    refs: set[Reference],
    employee_id: UUID | None,
    expected_rights_version: int | None,
) -> dict[Reference, Access]:
    if not refs:
        return {}
    spans, ids = zip(*sorted(refs), strict=True)
    rows = conn.execute(
        "SELECT r.is_span, r.id, e.id, a.usable_for_reasoning, "
        "a.raw_display_allowed, a.rights_version "
        "FROM unnest(%s::boolean[], %s::bigint[]) AS r(is_span, id) "
        "CROSS JOIN LATERAL (SELECT CASE WHEN r.is_span THEN ops.span_evidence_id(r.id) "
        "ELSE r.id END AS id) e "
        "CROSS JOIN LATERAL ops.evidence_access(e.id, %s::uuid) a",
        (list(spans), list(ids), employee_id),
    ).fetchall()
    result: dict[Reference, Access] = {}
    for is_span, identifier, evidence_id, usable, raw, version in rows:
        if usable is not True or type(raw) is not bool or evidence_id is None:
            raise EvidenceWithheld("unknown or unusable evidence")
        if expected_rights_version is not None and version != expected_rights_version:
            raise EvidenceWithheld("operational rights changed")
        result[is_span, identifier] = Access(evidence_id, raw)
    if result.keys() != refs:
        raise EvidenceWithheld("incomplete evidence check")
    return result


def check_ops_evidence_access(
    conn: Connection[TupleRow],
    evidence_ids: Iterable[int],
    employee_id: UUID | None,
    expected_rights_version: int | None = None,
) -> dict[int, Access]:
    """Return checked rights or withhold the dependent result."""
    refs = {(False, _identifier(value)) for value in evidence_ids}
    return {
        identifier: value
        for (_, identifier), value in _check(
            conn, refs, employee_id, expected_rights_version
        ).items()
    }


def contains_ops_evidence(node: Json) -> bool:
    if isinstance(node, dict):
        return any(key in node for key in (*_IDS, *_COLLECTIONS)) or any(
            contains_ops_evidence(value) for value in node.values()
        )
    return isinstance(node, list) and any(
        contains_ops_evidence(value) for value in node
    )


def _identifier(value: Json) -> int:
    if (
        isinstance(value, str)
        and value.isascii()
        and value.isdecimal()
        and len(value) <= 19
    ):
        value = int(value)
    if type(value) is not int or not 0 < value < 2**63:
        raise EvidenceWithheld("invalid evidence identifier")
    return value


def _references(node: dict[str, Json]) -> set[Reference]:
    return {
        (key == "evidence_span_id", _identifier(node[key]))
        for key in _IDS
        if key in node
    }


def _collect(node: Json, refs: set[Reference], *, citation: bool = False) -> None:
    if isinstance(node, list):
        for value in node:
            _collect(value, refs, citation=citation)
        return
    if not isinstance(node, dict):
        if citation:
            refs.add((False, _identifier(node)))
        return
    direct = _references(node)
    if citation and not direct and not any(key in node for key in _COLLECTIONS):
        raise EvidenceWithheld("unregistered citation")
    refs.update(direct)
    for key, value in node.items():
        _collect(value, refs, citation=key in _COLLECTIONS)


def _safe_reference(node: dict[str, Json], evidence_id: int) -> dict[str, Json]:
    out: dict[str, Json] = {"evidence_id": evidence_id, "raw_withheld": True}
    origin = node.get("origin")
    if isinstance(origin, str) and origin in _ORIGINS:
        out["origin"] = origin
    for key in ("said_at", "occurred_at"):
        value = node.get(key)
        if isinstance(value, str):
            try:
                out[key] = datetime.fromisoformat(value).isoformat()
            except ValueError:
                continue
    summary_ref = node.get("summary_ref")
    if isinstance(summary_ref, str):
        try:
            out["summary_ref"] = str(UUID(summary_ref))
        except ValueError:
            pass  # Only opaque references may cross this boundary.
    elif type(summary_ref) is int:
        out["summary_ref"] = summary_ref
    return out


def _screen(node: Json, access: dict[Reference, Access]) -> tuple[Json, bool]:
    if isinstance(node, list):
        children = [_screen(value, access) for value in node]
        return [value for value, _ in children], any(private for _, private in children)
    if not isinstance(node, dict):
        return node, False
    direct = {access[ref] for ref in _references(node)}
    if len(direct) > 1:
        raise EvidenceWithheld("mismatched evidence and span identifiers")
    checked = next(iter(direct), None)
    if checked is not None and not checked.raw_display_allowed:
        return _safe_reference(node, checked.evidence_id), True
    out: dict[str, Json] = {}
    private = False
    for key, value in node.items():
        if key in _COLLECTIONS:
            out[key], child_private = _screen_citations(value, access)
        else:
            out[key], child_private = _screen(value, access)
        private |= child_private
    if private and any(key in node for key in _COLLECTIONS):
        # Evidence envelopes can carry a derived finding and screened references.
        # Never carry arbitrary provider metadata beside a private citation.
        out = {
            key: value
            for key, value in out.items()
            if key in _COLLECTIONS or (key in _DERIVED_FIELDS and isinstance(value, str))
        }
    elif private:
        # Outer wrappers can carry provider metadata beside a nested reference.
        # Keep screened evidence branches, empty result lists and paging IDs.
        out = {
            key: value for key, value in out.items()
            if key not in _RAW_FIELDS and (
                not isinstance(value, (dict, list)) or not value
                or contains_ops_evidence(value)
                or (key == "continuation" and isinstance(value, dict)
                    and value.keys() == {"file_id", "after_span_id"}
                    and all(isinstance(v, str) and v.isascii() and v.isdecimal()
                            for v in value.values()))
            )
        }
    return out, private


def _screen_citations(node: Json, access: dict[Reference, Access]) -> tuple[Json, bool]:
    if isinstance(node, list):
        children = [_screen_citations(value, access) for value in node]
        return [value for value, _ in children], any(private for _, private in children)
    if isinstance(node, dict):
        return _screen(node, access)
    evidence_id = _identifier(node)
    return node, not access[False, evidence_id].raw_display_allowed


def redact_ops_payload(
    conn: Connection[TupleRow],
    payload: Json,
    employee_id: UUID | None = None,
    expected_rights_version: int | None = None,
) -> Json:
    """Strip private citation fields, or reject the whole dependent response."""
    if not contains_ops_evidence(payload):
        return payload
    refs: set[Reference] = set()
    _collect(payload, refs)
    if not refs:
        raise EvidenceWithheld("no registered evidence")
    return _screen(payload, _check(conn, refs, employee_id, expected_rights_version))[0]
