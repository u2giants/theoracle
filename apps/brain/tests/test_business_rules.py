"""#768 C1-BR: POP Business Logic Library as policy knowledge."""

from __future__ import annotations

from unittest.mock import Mock

from brain.answer.answer import _passage_text
from brain.intake import business_rules as br

PAGE = """---
summary: "x"
---

# Product rules

**Status:** Proposed

Intro text.

## Packaging is separate

**Status: Settled. Authority: Albert Hazan, chat 2026-10-20. Effective: 2026-10-20.**

Packaging and product move separately.

### What this changes

Child of a settled section.

## Backwards moves

**Status: Retired. Authority: Albert Hazan, chat 2026-10-25.**

Old rule text.

## Pricing (Settled, Albert Hazan, 2026-11-01)

Margin rule.

## Unknowns to collect

- Who approves skips.

## Plain proposal

Still a proposal.
"""

UNMARKED = "# Loose notes\n\n## A section\n\nNo status anywhere.\n"


def _by_heading(topic: br.Topic) -> dict[str, br.Section]:
    return {s.heading_path[-1]: s for s in topic.sections}


def test_section_status_precedence():
    t = br.parse_topic("docs/business-rules/p.md", PAGE)
    s = _by_heading(t)
    assert t.status == "Proposed"
    assert s["Product rules"].status == "Proposed"
    settled = s["Packaging is separate"]
    assert (settled.status, settled.authority, settled.effective_date) == (
        "Settled",
        "Albert Hazan, chat 2026-10-20",
        "2026-10-20",
    )
    assert s["What this changes"].status == "Settled"
    assert s["Backwards moves"].status == "Historical"
    assert s["Backwards moves"].authority == "Albert Hazan, chat 2026-10-25"
    assert s["Backwards moves"].effective_date is None
    assert s["Pricing (Settled, Albert Hazan, 2026-11-01)"].status == "Settled"
    assert (
        s["Pricing (Settled, Albert Hazan, 2026-11-01)"].effective_date == "2026-11-01"
    )
    assert s["Unknowns to collect"].status == "Unknown"
    assert s["Plain proposal"].status == "Proposed"


def test_unmarked_page_is_unknown_never_settled():
    t = br.parse_topic("docs/business-rules/loose.md", UNMARKED)
    assert {s.status for s in t.sections} == {"Unknown"}


def test_passages_carry_policy_metadata_and_permalink():
    t = br.parse_topic("docs/business-rules/p.md", PAGE)
    rows = br.passages(t, "abc123")
    text, loc = next(
        r for r in rows if r[1]["heading_path"][-1] == "Packaging is separate"
    )
    assert loc["kind"] == "policy" and loc["rule_status"] == "Settled"
    assert loc["permalink"] == (
        "https://github.com/popcre/shared-db/blob/abc123/docs/business-rules/p.md"
        "#packaging-is-separate"
    )
    assert loc["permalink"] in text


def test_answer_context_labels_each_status():
    def tag(status: str) -> str:
        loc = {
            "origin": "business_rules",
            "rule_status": status,
            "authority": "Albert Hazan",
            "effective_date": "2026-12-13",
        }
        return _passage_text(
            {
                "id": "c1",
                "text": "body",
                "locator": loc,
                "rag_only": True,
                "source_role": "ideal_policy",
            }
        )

    assert "[POP RULE — SETTLED — Albert Hazan — 2026-12-13]" in tag("Settled")
    assert "[PROPOSED POP RULE — NOT APPROVED]" in tag("Proposed")
    assert "[UNKNOWN — POP HAS NOT DECIDED THIS]" in tag("Unknown")
    assert "[HISTORICAL POP RULE — NO LONGER IN FORCE]" in tag("Historical")
    for status in ("Settled", "Proposed", "Unknown"):
        assert "IDEAL POLICY" not in tag(status)
        assert "OPERATIONAL RECORD" not in tag(status)


def test_unchanged_snapshot_retries_missing_embeddings():
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = ("sha1",)
    conn.execute.return_value.fetchall.return_value = [("chunk1", "rule text")]

    result = br.sync(conn, "sha1", None, {"docs/business-rules/p.md": PAGE})

    assert result["skipped"] is True
    assert result["todo"] == [("chunk1", "rule text")]
    query, params = conn.execute.call_args.args
    assert "s.retracted_at IS NULL AND c.embedding IS NULL" in query
    assert params == (br.ORIGIN,)


def test_sync_stores_skips_versions_and_retracts(db):
    files = {"docs/business-rules/p.md": PAGE, "docs/business-rules/loose.md": UNMARKED}
    first = br.sync(db, "sha1", "2026-12-13T00:00:00Z", files)
    db.commit()
    assert (first["created"], first["skipped"]) == (2, False)
    assert len(first["todo"]) == len(br.passages(br.parse_topic("p", PAGE), "sha1")) + 1

    rows = db.execute(
        "SELECT read_state, map_eligible, source_role, ingest_tier FROM cmap.source "
        "WHERE origin = 'business_rules' AND retracted_at IS NULL"
    ).fetchall()
    assert rows and all(r == ("read", False, "ideal_policy", "rag_only") for r in rows)
    # Policy passages are not queued for any extraction.
    assert db.execute("SELECT count(*) FROM cmap.job").fetchone()[0] == 0

    again = br.sync(db, "sha1", None, files)
    assert again["skipped"] is True

    changed = dict(files)
    changed["docs/business-rules/p.md"] = PAGE + "\n## New rule\n\nMore.\n"
    del changed["docs/business-rules/loose.md"]
    third = br.sync(db, "sha2", None, changed)
    db.commit()
    assert (third["versioned"], third["retracted"]) == (1, 1)
    live = db.execute(
        "SELECT external_ref FROM cmap.source WHERE origin = 'business_rules' "
        "AND retracted_at IS NULL"
    ).fetchall()
    assert live == [("docs/business-rules/p.md",)]
    assert br.library_commit(db) == "sha2"
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.process_event WHERE source_id IN "
            "(SELECT id FROM cmap.source WHERE origin = 'business_rules')"
        ).fetchone()[0]
        == 0
    )


def test_sync_renames_unchanged_topic(db):
    old_path = "docs/business-rules/old.md"
    new_path = "docs/business-rules/new.md"
    br.sync(db, "sha1", None, {old_path: PAGE})

    result = br.sync(db, "sha2", None, {new_path: PAGE})

    assert (result["created"], result["retracted"]) == (1, 1)
    assert result["todo"]
    assert all(br.permalink("sha2", new_path, "") in text for _, text in result["todo"])
