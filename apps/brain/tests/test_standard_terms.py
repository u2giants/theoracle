"""POP's glossary page → the words answers and questions use (popcre/shared-db#8064)."""

from __future__ import annotations

import re
from typing import Any

import pytest

from brain import constitution as con
from brain import contradictions
from brain import standard_terms as st
from brain.graph import communities
from brain.intake import business_rules as br

PAGE = """---
summary: x
---
# Standard terms

**Status:** Settled

## Licensing

| Standard term | Meaning | Do not use | Settled in |
|---|---|---|---|
| **Approval** | A yes from whoever holds the decision. | "sign-off", "go-ahead", "green light", "clearance" | [Rule](x.md#y) |
| **POE NJ** and **POE L.A.** | Sales-order terms. | "DDP" | [Rule](x.md#z) |

## Terms staff use

| Term | Meaning | Also fine | Do not use | Used |
|---|---|---|---|---|
| **Concept approval** | The Licensor's approval of the [design](d.md). | concept approved | "go-ahead", "sign-off" | 398 |
| **Sales sheet** | The sheet of designs shown to a customer. | none | "sell sheet" (6 uses) | 186 |
| **DesignFlow** | POP's product system. | Dflow | "the portal" | most |

| Term | Meaning | Also fine | Used |
|---|---|---|---|
| **Die line** | Where packaging is cut. | dieline | 226 |

- **Picks** (393) and **selections** (167) are still open.
"""
BARRED = frozenset({"sign-off", "go-ahead", "green light", "clearance"})


def test_page_tables_are_read_by_their_headings() -> None:
    terms = {t["term"]: t for t in st.parse_page(PAGE)}
    assert list(terms) == [
        "Approval", "POE NJ", "POE L.A.", "Concept approval", "Sales sheet", "DesignFlow",
        "Die line",
    ]
    assert terms["Concept approval"] == {
        "term": "Concept approval",
        "definition": "The Licensor's approval of the design.",
        "aliases": ["concept approved"],
        "avoid": '"go-ahead", "sign-off"',
    }
    assert terms["Sales sheet"]["avoid"] == '"sell sheet"'
    assert terms["Die line"]["avoid"] == ""
    assert st.approval_words(list(terms.values())) == BARRED


@pytest.mark.parametrize(
    ("wrote", "said"),
    [
        ("Who gives the final go-ahead for the licensor's concept?",
         "Who gives the final approval for the licensor's concept?"),
        ("Who gives the licensor concept go-ahead?", "Who gives the licensor concept approval?"),
        ("After QC signs off, who gives final sign-off on artwork?",
         "After QC approves, who gives final approval on artwork?"),
        ("Who signs off on art files?", "Who approves art files?"),
        ("Who signs off that cartons are complete?", "Who confirms that cartons are complete?"),
        ("Samples must be signed off by QC [2].", "Samples must be approved by QC [2]."),
        ("Is a sign-off needed before a signed-off sample ships?",
         "Is an approval needed before an approved sample ships?"),
        ("Does licensor approval sign-off come first?", "Does licensor approval come first?"),
        ("The QC sample-signoff route", "The QC sample-approval route"),
        ("Sign-offs are late.", "Approvals are late."),
        ("Who gives the green light to ship?", "Who gives the approval to ship?"),
    ],
)
def test_barred_words_for_an_approval_are_replaced(wrote: str, said: str) -> None:
    assert st.in_pop_words(wrote, BARRED) == said


@pytest.mark.parametrize(
    "text",
    [
        "Which statement is correct: “The licensor gives the go-ahead” or “QC sign-off first”?",
        'The log column is called "Licensor sign-off date".',
        "The email signature sign-off names the sender.",
        "In what order do these steps actually happen: QC sign-off -> photo confirmation?",
        "PRECEDES cycle: QC sign-off -> photos -> QC sign-off (relation ids: a, b)",
        "It is stage 8, Sample Sign-Off, in the process walkthrough.",
        "Customs clearance takes three days.",
        "The green light on the lamp stays on.",
        "Can the factory go ahead with production?",
        "The log says “awaiting licensor sign-off, then the go-ahead",
        'The note reads "QC sign-off first',
        "> QC sign-off comes first.",
        "| Step | Text |\n| 1 | licensor sign-off received |",
        "See [Licensor sign-off guide](https://example.test/sign-off).",
        "Move the task to the sample signed off status in ClickUp.",
        "The DesignFlow status is signed off by QC.",
        "大货生产前需要 QC sign-off。",
        "The coordinator wrote that she signed off the sample.",
        "According to the QC lead, the go-ahead came late.",
    ],
)
def test_quotes_names_and_other_meanings_stay(text: str) -> None:
    assert st.in_pop_words(text, BARRED) == text


def test_a_quote_stays_while_the_words_around_it_change() -> None:
    assert st.in_pop_words(
        "The licensor go-ahead is late: “we await sign-off”. Who chases the go-ahead?", BARRED
    ) == "The licensor approval is late: “we await sign-off”. Who chases the approval?"


def test_nothing_is_replaced_once_the_page_stops_barring_it() -> None:
    assert st.in_pop_words("QC sign-off", frozenset({"go-ahead"})) == "QC sign-off"
    assert st.in_pop_words("QC sign-off", frozenset()) == "QC sign-off"


def test_a_word_staff_use_is_never_swapped_for_another() -> None:
    """Owner, 2026-12-30: "if staff use both then they're both ok"."""
    text = (
        "The picks and selections went to the factory, the vendor and the supplier with a "
        "mockup, a comp view, the SKU and the style number."
    )
    assert st.in_pop_words(text, BARRED) == text
    both = st.parse_page(
        "| Term | Meaning | Also fine | Do not use |\n|---|---|---|---|\n"
        "| **Factory** | Makes the goods. | vendor, supplier | none |\n"
        "| **PPS** | The pre-production sample. | none | "
        '"prototype", which staff use for an early 3D model |\n'
    )
    assert [t["avoid"] for t in both][0] == ""
    early = "The prototype is an early 3D model."
    assert st.in_pop_words(early, BARRED | st.approval_words(both)) == early
    assert both[0]["aliases"] == ["vendor", "supplier"]
    assert con.render_wording(both, "Ask the vendor or the supplier.") == ""


def test_an_answer_keeps_its_numbers_sources_and_sentences() -> None:
    from brain.answer.answer import _support_slices

    answer = (
        "The licensor go-ahead takes 12.5 days [1][2]. QC signs off on 3 of 4 samples. [3]\n\n"
        "- Who gives the final sign-off is not recorded [4].\n"
        "- A signed-off sample ships in 2 days [calc:1a2b3c4d]."
    )
    said = st.in_pop_words(answer, BARRED)
    assert "go-ahead" not in said
    assert "sign" not in said
    assert re.findall(r"\[[^\]]+\]|\d+(?:\.\d+)?", said) == re.findall(
        r"\[[^\]]+\]|\d+(?:\.\d+)?", answer
    )
    before, after = _support_slices(answer), _support_slices(said)
    assert [separator for _, separator in after] == [separator for _, separator in before]


def test_framing_lists_barred_words_and_a_barred_phrase_finds_its_term() -> None:
    terms = st.parse_page(PAGE)
    wording = con.render_wording(terms)
    assert '- Concept approval; not: "go-ahead", "sign-off"' in wording
    assert "Sales sheet" not in wording  # nothing here calls it a "sell sheet"
    assert '- Sales sheet; not: "sell sheet"' in con.render_wording(terms, "Send the sell sheet.")
    assert con.count_tokens(wording) < 400
    assert wording in con.render_framing(None, [], wording)
    found = con.matching_terms(terms, "Did the licensor give the go-ahead?")
    assert [t["term"] for t in found] == ["Approval", "Concept approval"]
    assert con.render_framing(None, []) == ""
    assert con.render_wording([]) == ""


def _rows(db: Any) -> dict[str, tuple[Any, ...]]:
    return {
        r[0]: tuple(r[1:])
        for r in db.execute("SELECT term, status, definition FROM cmap.business_term").fetchall()
    }


def test_library_sync_mirrors_the_page_and_settles_duplicates(db: Any) -> None:
    db.execute(
        "INSERT INTO cmap.business_term (term, normalized_term, definition, aliases) VALUES "
        "('Designflow', 'designflow', 'Drafted.', '{}'), "
        "('D flow', 'd flow', 'Drafted.', '{DesignFlow}'), "
        "('Concept Approved', 'concept approved', 'Drafted.', '{}'), "
        "('CBM', 'cbm', 'Volume.', '{}')"
    )
    first = br.sync(db, "c1", None, {st.PAGE: PAGE})["glossary"]
    assert first == {"terms": 7, "written": 7, "removed": 0, "duplicates": 2}
    rows = _rows(db)
    assert rows["DesignFlow"] == ("canonical", "POP's product system.")
    assert "Designflow" not in rows
    assert rows["D flow"][0] == rows["Concept Approved"][0] == "deprecated"
    assert rows["CBM"][0] == "proposed"  # not on the page: left for a person
    # The same snapshot again changes nothing.
    again = br.sync(db, "c1", None, {st.PAGE: PAGE})
    assert again["skipped"]
    assert again["glossary"]["written"] == 0
    # A term taken off the page stops being used, and comes back with the page.
    shorter = "\n".join(ln for ln in PAGE.splitlines() if "**Die line**" not in ln)
    assert br.sync(db, "c2", None, {st.PAGE: shorter})["glossary"]["removed"] == 1
    assert _rows(db)["Die line"][0] == "deprecated"
    assert st.sync_page(db, PAGE)["written"] == 1
    assert _rows(db)["Die line"][0] == "canonical"
    # A page that cannot be read leaves the stored terms.
    assert st.sync_page(db, "# Moved")["terms"] == 0
    assert _rows(db)["DesignFlow"][0] == "canonical"


def test_new_questions_are_written_in_pop_words(db: Any) -> None:
    st.sync_page(db, PAGE)
    db.commit()
    con.clear_cache()

    class Frontier:
        prompt = ""

        def ask(self, prompt: str) -> dict[str, Any]:
            self.prompt = prompt
            return {
                "title": "Licensor concept go-ahead and sample photos",
                "title_en": "The “QC sign-off” column",
                "summary": "s",
                "findings": [],
                "open_questions": ["Who gives the licensor concept go-ahead?"],
            }

    frontier = Frontier()
    report = communities._ask_report(frontier, "Licensing", "", "DATA")  # type: ignore[arg-type]
    assert report["open_questions"] == ["Who gives the licensor concept approval?"]
    assert report["title"] == "Licensor concept approval and sample photos"
    assert report["title_en"] == "The “QC sign-off” column"
    assert "- Concept approval; not:" in frontier.prompt
    assert "{{" not in frontier.prompt
    question = "Which is right: “go-ahead” or “no go-ahead”?"
    contradictions._write_gap(db, question, "QC sign-off differs.", [], [])
    assert db.execute("SELECT question, why FROM cmap.open_question").fetchone() == (
        question,
        f"{contradictions.GAP_WHY_PREFIX}QC approval differs.",
    )
