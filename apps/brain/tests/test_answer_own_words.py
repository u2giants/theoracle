"""An answer never repeats a withheld source word for word (#2053). Synthetic text."""

from __future__ import annotations

from typing import Any

import pytest
from test_answer import _seed_text

from brain import own_words
from brain.answer import answer as answer_mod
from brain.config import get_settings
from brain.text_util import fold_key

RAW = (
    "Hi all, please hold the blue canvas samples for order QX-4417 until the "
    "buyer at Northgate confirms the new carton size. Thanks for your help."
)
COPY = (
    "Please hold the blue canvas samples for order QX-4417 until the buyer at "
    "Northgate confirms the new carton size. [1]"
)
OWN = "Samples of QX-4417 in blue wait on Northgate approving a different carton. [1]"


@pytest.fixture()
def ask(db: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Check one draft against ``RAW`` from ``origin``; every sentence is supported."""

    def run(
        origin: str | None,
        draft: str = COPY,
        rewrite: str | None = OWN,
        unknowns: list[str] | None = None,
        also_open: str | None = None,
    ) -> dict[str, Any]:
        source = _seed_text(db, RAW, "own-words")
        db.execute("UPDATE cmap.source SET origin = %s WHERE id = %s", (origin, source))
        citations = [{"source_id": source, "quote": RAW[8:60]}]
        if also_open:
            citations.append(
                {"source_id": _seed_text(db, also_open, "open"), "quote": also_open}
            )
        db.commit()
        rewritten: list[str] = []

        def fake_rewrite(sentence: str, *_: Any) -> tuple[str | None, int]:
            rewritten.append(sentence)
            return rewrite, 0

        monkeypatch.setattr(answer_mod, "_support_verdict", lambda *_: ("supported", 0))
        monkeypatch.setattr(answer_mod, "_rewrite_sentence", fake_rewrite)
        result = answer_mod._verify_support(
            {"answer_md": draft, "citations": citations, "unknowns": unknowns or []},
            get_settings(),
            {},
        )
        return result | {"_rewritten": rewritten}

    return run


@pytest.mark.parametrize("origin", ["email", "teams_chat", "clickup"])
def test_a_withheld_source_is_put_in_other_words(ask: Any, origin: str) -> None:
    out = ask(origin)
    assert out["_rewritten"] == [COPY]
    assert out["answer_md"] == OWN
    assert out["answered"] is True and out["unknowns"] == []


def test_an_open_source_may_still_be_quoted(ask: Any) -> None:
    out = ask(None)
    assert out["_rewritten"] == []
    assert out["answer_md"] == COPY


def test_words_an_open_source_also_says_may_be_repeated(ask: Any) -> None:
    out = ask("email", draft=COPY.replace("[1]", "[1] [2]"), also_open=RAW)
    assert out["_rewritten"] == []


@pytest.mark.parametrize(
    "rewrite",
    [
        None,
        COPY,
        # Still six ordinary words in a row.
        "Everyone must hold the blue canvas samples for order QX-4417. [1]",
        # The order number is lost.
        "Samples in blue wait on Northgate approving a different carton. [1]",
    ],
)
def test_a_sentence_that_still_copies_is_left_out(ask: Any, rewrite: str | None) -> None:
    out = ask("email", rewrite=rewrite)
    assert "carton" not in out["answer_md"] and "samples" not in out["answer_md"]
    # Nor does its text come back as an open question.
    assert out["unknowns"] == [answer_mod.LEFT_OUT]


def test_the_models_own_unknowns_do_not_copy_either(ask: Any) -> None:
    kept = "Whether the carton size changed."
    out = ask("email", draft=OWN, unknowns=[COPY.removesuffix(" [1]"), kept])
    assert out["answer_md"] == OWN
    assert out["unknowns"] == [answer_mod.LEFT_OUT, kept]


def test_a_withheld_passage_that_was_read_but_not_cited_counts(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = _seed_text(db, RAW, "read")
    db.execute("UPDATE cmap.source SET origin = 'email' WHERE id = %s", (read,))
    chunk = db.execute(
        "SELECT id::text FROM cmap.chunk WHERE source_id = %s", (read,)
    ).fetchone()[0]
    db.commit()
    summary = "QX-4417 is on hold: Northgate has not approved a carton."
    monkeypatch.setattr(answer_mod, "_support_verdict", lambda *_: ("supported", 0))
    monkeypatch.setattr(answer_mod, "_rewrite_sentence", lambda *_: (OWN, 0))
    out = answer_mod._verify_support(
        {
            "answer_md": COPY,
            "citations": [{"source_id": _seed_text(db, summary, "o"), "quote": summary}],
            "unknowns": [COPY.removesuffix(" [1]")],
            "_trace": {"items_kept_in_budget": [{"id": chunk}]},
        },
        get_settings(),
        {},
    )
    assert out["answer_md"] == OWN
    assert out["unknowns"] == [answer_mod.LEFT_OUT]


def test_names_numbers_and_codes_are_not_a_copy() -> None:
    line = "Order QX-4417 QX-4418 QX-4419 for Northgate Blue Canvas Wall Art Set, 12/03/2026, 4,800 pcs"
    withheld = (own_words.folded(f"see {line} today"),)
    assert not own_words.copies(line + " [1]", withheld, ())


def test_a_number_beside_chinese_words_is_only_the_number() -> None:
    """#2373: a right rewrite was refused because its number had other words beside it."""
    assert own_words.codes("订单QX-4417共4,800件") == own_words.codes("QX-4417: 4,800 pcs")
    assert own_words.codes("共4,800件") != own_words.codes("共4,900件")
    # A size word is part of the number: 5万 is 50,000, not 5.
    assert not own_words.codes("5万件") <= own_words.codes("5")
    assert own_words.codes("5万件") <= own_words.codes("5万")
    assert own_words.codes("3月12日") == {"3", "12"} and own_words.codes("共12件") == {"12"}
    assert own_words.codes("约3百万件，千万别发") == {"3百万"}


def test_folding_matches_fold_key() -> None:
    text = "".join(map(chr, range(128))) + " Don't  hold QX-4417, please. Café’s 請保留蓝色QX样品，谢谢。\n"
    slow = " ".join(own_words._words(fold_key(text)))
    assert own_words.folded(text) == f" {slow} "


def test_chinese_copies_are_found() -> None:
    raw = "请在买家确认新的纸箱尺寸之前保留蓝色样品"
    withheld = (own_words.folded(raw),)
    assert own_words.copies(f"工厂说{raw}。[1]", withheld, ())
    assert not own_words.copies("纸箱尺寸未定，蓝色样品先不寄。[1]", withheld, ())


def test_checking_many_texts_at_once_finds_the_same_copies() -> None:
    raw = "请在买家确认新的纸箱尺寸之前保留蓝色样品"
    held = ("|".join(map(own_words.folded, (RAW, raw, "wait for the"))), own_words.folded("a b"))
    shown = (own_words.folded("wait for the"),)
    texts = [COPY, OWN, f"工厂说{raw}。", "", "Hold it", RAW, "one two three four five six seven"]
    items = [(text, side, open_) for text in texts for side in (held, ()) for open_ in ((), shown, held)]
    slow = [i for i, item in enumerate(items) if own_words.copies(*item)]
    assert own_words._copying(items) == slow
    assert len(slow) == 6  # three texts copy, unless an open source says it too
