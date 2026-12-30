"""#768 C1-BR: POP Business Logic Library as policy knowledge."""

from __future__ import annotations

import pytest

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
    from brain.answer.answer import _passage_text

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
    assert rows and all(r == ("read", False, "ideal_policy", "full") for r in rows)
    # Policy passages are not queued for any extraction.
    assert db.execute("SELECT count(*) FROM cmap.job").fetchone()[0] == 0

    again = br.sync(db, "sha1", None, files)
    assert again["skipped"] is True
    assert sorted(again["todo"]) == sorted(first["todo"])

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
    assert br.library_commit(db) == f"sha2@{br.PARSER_VERSION}"
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.process_event WHERE source_id IN "
            "(SELECT id FROM cmap.source WHERE origin = 'business_rules')"
        ).fetchone()[0]
        == 0
    )


def test_renamed_topic_keeps_only_new_passages_pending(db):
    br.sync(db, "sha1", None, {"old.md": UNMARKED})
    renamed = br.sync(db, "sha2", None, {"new.md": UNMARKED})
    assert (renamed["created"], renamed["retracted"]) == (1, 1)
    assert len(renamed["todo"]) == 1
    assert "/sha2/new.md" in renamed["todo"][0][1]


def test_function_scope_never_hides_business_rules():
    from brain.answer.answer import _retrieval_filters

    _sup, where, _params = _retrieval_filters(
        False, ["00000000-0000-0000-0000-000000000001"], None
    )
    assert "s.origin = 'business_rules' OR EXISTS" in where


def test_lead_status_sentence_is_recognized():
    md = (
        "# T\n\n**Status:** Proposed\n\n## Who owns duty\n\n"
        "**Settled, December 13, 2026 (owner statement, Albert Hazan, chat).** "
        "Sourcing personnel own costs.\n"
    )
    sec = _by_heading(br.parse_topic("docs/business-rules/t.md", md))["Who owns duty"]
    assert (sec.status, sec.authority, sec.effective_date) == (
        "Settled",
        "owner statement, Albert Hazan, chat",
        "2026-12-13",
    )


@pytest.mark.parametrize(
    ("lead", "authority", "effective"),
    [
        ("Settled - Albert Hazan, 2026-12-17.", "Albert Hazan, 2026-12-17", None),
        (
            "Settled — owner ruling by Albert Hazan, 2026-09-06:",
            "owner ruling by Albert Hazan, 2026-09-06",
            None,
        ),
        (
            "Settled by Albert Hazan, 2026-12-24 (chat):",
            "Albert Hazan, 2026-12-24",
            None,
        ),
        (
            "Settled 2026-11-24 (Albert, confirmed by ColdLion).",
            "Albert, confirmed by ColdLion",
            "2026-11-24",
        ),
    ],
)
def test_a_settled_section_on_a_proposed_page_is_settled(lead, authority, effective):
    md = (
        f"# T\n\n**Status:** Proposed\n\n## Late samples\n\n**{lead}** Text.\n\n"
        "## Other\n\nText.\n"
    )
    sections = _by_heading(br.parse_topic("t.md", md))
    late = sections["Late samples"]
    assert (late.status, late.authority, late.effective_date) == (
        "Settled",
        authority,
        effective,
    )
    assert sections["Other"].status == "Proposed"


# Every way the library opens a section, with invented text.
@pytest.mark.parametrize(
    ("opening", "status"),
    [
        ("**Status:** Settled", "Settled"),
        (
            "**Status: Settled. Authority: A. Person. Effective: 2026-10-20.**",
            "Settled",
        ),
        ("**Settled.**", "Settled"),
        (
            "**Settled, December 13, 2026 (owner statement, A. Person, chat).**",
            "Settled",
        ),
        ("**Settled, owner ruling by A. Person, 2026-12-21.**", "Settled"),
        ("**Settled: practice reported by A. Person, 2026-09-25.**", "Settled"),
        ("**Settled (A. Person, 2026-11-10, relaying the salesmen).**", "Settled"),
        ("**Settled - A. Person, 2026-12-17.**", "Settled"),
        ("**Settled - A. Person, 2026-11-27 ([rulings](r.md)).**", "Settled"),
        ("**Settled — A. Person, 2026-09-06.**", "Settled"),
        ("**Settled — verified against the live list on 2026-08-18.**", "Settled"),
        ("**Settled by A. Person, 2026-12-24 (chat):**", "Settled"),
        ("**Settled 2026-11-24 (A. Person, confirmed).**", "Settled"),
        ("**Historical.**", "Historical"),
        ("**Historical (retired 2026-10-21).**", "Historical"),
        ("**Superseded, 2026-08-31.**", "Historical"),
        ("**Superseded (A. Person, 2026-08-31).**", "Historical"),
        ("**Unknown:**", "Unknown"),
        ("**Unknown, measured 2026-09-07.**", "Unknown"),
        ("**Proposed (not yet approved):**", "Proposed"),
        ("**Superseded 2026-08-31; checked again 2026-09-17.**", "Historical"),
        ("**Unknown — two causes.**", "Unknown"),
        # These settle nothing: the page's own status stays.
        ("**Historical formula question, resolved 2026-10-09.**", "Proposed"),
        ("**Settled later (A. Person, 2026-11-25):**", "Proposed"),
        ("**Settled for some pack variants — A. Person.**", "Proposed"),
        ("**Settled-looking rules**", "Proposed"),
        ("**Former status: Settled 2026-10-09.**", "Proposed"),
        ("Items wait.\n\n**Settled - A. Person, 2026-12-17.**", "Proposed"),
        ("This waits until the page is Settled - A. Person decides.", "Proposed"),
    ],
)
def test_each_form_of_opening_gives_the_right_status(opening, status):
    md = f"# T\n\n**Status:** Proposed\n\n## Packs\n\n{opening} Text.\n"
    assert _by_heading(br.parse_topic("t.md", md))["Packs"].status == status


# A replaced or open rule on a settled page must never be told to staff as valid.
@pytest.mark.parametrize(
    "rest", ["- A. Person", "— A. Person", "by A. Person", "2026-12-17"]
)
@pytest.mark.parametrize(
    ("word", "status"),
    [
        ("Proposed", "Proposed"),
        ("Unknown", "Unknown"),
        ("Historical", "Historical"),
        ("Superseded", "Historical"),
        ("Retired", "Historical"),
    ],
)
def test_an_open_or_replaced_section_lowers_a_settled_page(word, status, rest):
    md = f"# T\n\n**Status:** Settled\n\n## Packs\n\n**{word} {rest}.** Text.\n"
    assert _by_heading(br.parse_topic("t.md", md))["Packs"].status == status


@pytest.mark.parametrize(
    ("opening", "said"),
    [
        (
            "**Status: Settled for moving forward; Proposed for moving back.\nAuthority: A. Person.**",
            "Settled for moving forward; Proposed for moving back",
        ),
        (
            "**Status:** Settled for ownership (A. Person). Durations are Unknown as marked.",
            "Settled for ownership (A. Person). Durations are Unknown as marked",
        ),
        (
            "**Status: Settled in part; the remainder is Unknown.** Authority: A. Person.",
            "Settled in part; the remainder is Unknown",
        ),
        (
            "**Settled - A. Person: forward moves; backward moves are Proposed.**",
            "Settled - A. Person: forward moves; backward moves are Proposed",
        ),
        (
            "An introduction.\n\n**Status:** Settled for moving forward; Proposed for moving back.",
            "Settled for moving forward; Proposed for moving back",
        ),
        ("**Settled - A. Person, 2026-12-17.** A proposed change was turned down.", ""),
        ("**Settled.** Text.\n\n**Unknown:** the date.", ""),
        ("**Status:** Settled\n\nA proposed item waits.", ""),
        ("**Proposed; the date is Unknown.**", ""),
    ],
)
def test_a_settled_section_with_an_open_part_says_which(opening, said):
    md = f"# T\n\n**Status:** Settled\n\n## Moves\n\n{opening}\n\n### Detail\n\nText.\n"
    stored = [p for p in br.passages(br.parse_topic("t.md", md), "sha") if "Moves" in p[0]]
    assert len(stored) == 2
    for text, locator in stored:
        if said:
            assert br.rule_tag(locator) == f"[POP RULE — PARTLY SETTLED — {said}]"
            assert f"Rule status: Partly settled — {said}" in text
        else:
            assert "PARTLY" not in br.rule_tag(locator)
            assert "Partly" not in text


def test_an_unrecognised_status_opening_is_logged_once(caplog):
    md = (
        "# T\n\n**Status:** Proposed\n\n## New form\n\n**Settled at the meeting.** Text.\n\n"
        "## Known form\n\n**Settled - A. Person, 2026-12-17.** Text.\n\n## Plain\n\nText.\n"
    )
    br.parse_topic("t.md", md)
    assert [r.getMessage() for r in caplog.records] == [
        "business rules: status opening not recognised, Proposed taken: t.md › New form"
    ]


def test_passage_text_is_plain_and_quotable():
    md = (
        "# T\n\n**Status:** Settled\n\n## Costing\n\nCosting lives in RFQ, part of\n"
        "DesignFlow. **Sourcing personnel** own it; see [`rfq.md`](rfq.md).\n"
    )
    text = br.passages(br.parse_topic("docs/business-rules/t.md", md), "c")[-1][0]
    assert (
        "Costing lives in RFQ, part of DesignFlow. Sourcing personnel own it; see rfq.md."
        in text
    )


def test_bold_prose_does_not_approve_a_proposed_section():
    md = (
        "# T\n\n**Status:** Proposed\n\n## Invoices\n\n"
        "**Settled invoices** are archived.\n\n### Retention\n\nKeep them.\n"
    )
    sections = _by_heading(br.parse_topic("t.md", md))
    assert sections["Invoices"].status == sections["Retention"].status == "Proposed"


def test_lead_status_keeps_effective_date_separate_from_authority():
    md = (
        "# T\n\n**Status:** Proposed\n\n## Date only\n\n"
        "**Settled, December 13, 2026.**\n\n## With attribution\n\n"
        "**Settled, December 13, 2026 (Albert Hazan, chat 2026-12-14).**\n"
    )
    sections = _by_heading(br.parse_topic("t.md", md))
    assert sections["Date only"].authority is None
    assert sections["Date only"].effective_date == "2026-12-13"
    assert sections["With attribution"].authority == "Albert Hazan, chat 2026-12-14"
    assert sections["With attribution"].effective_date == "2026-12-13"


def test_passage_preserves_code_identifiers_and_lines():
    md = (
        "# T\n\n## Costing\n\nRead `cost__usd`.\n\n"
        "```python\nif ready:\n    cost__usd = 1\n```\n"
    )
    text, _ = br.passages(br.parse_topic("t.md", md), "c")[0]
    assert "Read cost__usd." in text
    assert "if ready:\n    cost__usd = 1" in text


def test_reload_keeps_old_rules_until_the_new_have_vectors(db, monkeypatch):
    """#1920: the rules search needs vectors, so the swap is one commit."""
    from brain import embed
    from brain.config import get_settings

    cfg = get_settings().model_copy(update={"business_rules_sync_enabled": True})
    library = {"commit": "sha1", "page": PAGE}
    monkeypatch.setattr(
        br,
        "fetch_library",
        lambda client: (library["commit"], None, {"p.md": library["page"]}),
    )

    def findable() -> set[str]:
        rows = db.execute(
            "SELECT DISTINCT s.id::text FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
            "WHERE s.origin = 'business_rules' AND s.retracted_at IS NULL "
            "AND c.embedding IS NOT NULL"
        ).fetchall()
        db.rollback()
        return {r[0] for r in rows}

    seen: list[set[str]] = []
    open_writes: list[int] = []
    failing = {"on": False}

    def vectors(texts, *args, **kwargs):
        seen.append(findable())
        # Nothing is left open in the database while the vectors are made.
        open_writes.append(
            db.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND pid <> pg_backend_pid() AND state LIKE 'idle in transaction%'"
            ).fetchone()[0]
        )
        db.rollback()
        if failing["on"]:
            raise embed.EmbedError("down")
        return [[0.1] * cfg.brain_embed_dims for _ in texts]

    monkeypatch.setattr(embed, "embed_texts", vectors)
    br.run_business_rules_sync(cfg)
    old = findable()
    assert len(old) == 1

    library.update(commit="sha2", page=PAGE + "\n## New rule\n\nMore.\n")
    failing["on"] = True
    with pytest.raises(embed.EmbedError):
        br.run_business_rules_sync(cfg)
    assert findable() == old

    failing["on"] = False
    br.run_business_rules_sync(cfg)
    assert seen[-1] == old
    assert set(open_writes) == {0}
    new = findable()
    assert len(new) == 1 and new != old
