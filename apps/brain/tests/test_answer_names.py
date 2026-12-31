"""Who said it is named, except when the words blame somebody (#3259). Made-up people."""

from __future__ import annotations

import logging
import time
from typing import Any

import pytest

from brain.answer import answer as answer_mod
from brain.answer import names, tidy
from brain.config import get_settings

ANA = names.colleague("Ana Diaz", "ana@example.com")
BEN = names.colleague("Ben Okoro")
assert ANA and BEN
GEMINI, D13 = names.HIDE_FROM


def _run(
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
    chance: Any,
    question: str = "What happened with the frames?",
    citations: list[dict[str, Any]] | None = None,
    unknowns: list[str] | None = None,
) -> dict[str, Any]:
    """``chance(name, text)`` plays the decision model."""

    def post(text: str, asked: dict[str, Any], **_: Any) -> dict[str, Any]:
        name = asked["blame"]["instructions"].split(",")[0].removeprefix("Does ")
        return {"answers": {"blame": {"probabilities": {"blames": chance(name, text)}}}}

    monkeypatch.setattr(names, "post_decision", post)
    monkeypatch.setattr(names, "_models", lambda _settings: [GEMINI])
    return names.hide_who_blames(
        question,
        {"answer_md": answer, "citations": citations or [], "unknowns": unknowns or []},
        get_settings(),
        lambda _cites: [ANA, BEN],
        answer_mod._support_slices,
        lambda slices, left: tidy.assemble(slices, left, {}, answer_mod._is_heading),
        answer_mod._keep_referenced_citations,
        answer_mod.NOT_VERIFIED,
    )


def _ana_blames(name: str, _text: str) -> float:
    return 0.9 if name == "Ana Diaz" else 0.01


def test_a_decision_keeps_its_name(monkeypatch: pytest.MonkeyPatch) -> None:
    cites = [
        {"quote": "Ship by air.", "title": "Mail", "locator": {"speaker": "Ana Diaz"}}
    ]
    text = "Ana Diaz decided to ship by air [1]."
    out = _run(monkeypatch, text, lambda *_: 0.0, citations=cites)
    assert out["answer_md"] == text
    assert out["citations"][0]["locator"] == {"speaker": "Ana Diaz"}


def test_only_the_one_who_blames_loses_the_name_everywhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cites = [
        {
            "quote": "Ana Diaz: Ben forgot the labels again.",
            "title": "Notes of Ana Diaz",
            "locator": {"speaker": "Ana Diaz", "turn": 2},
        }
    ]
    out = _run(
        monkeypatch,
        "Ana Diaz, the buyer, said that Ben Okoro forgot the labels [1].\n\n"
        "- **Ana** chose the box.\n- The box was Ana's choice.",
        _ana_blames,
        citations=cites,
        unknowns=["What did Ana Diaz answer?"],
    )
    assert out["answer_md"] == (
        "A colleague said that Ben Okoro forgot the labels [1].\n\n"
        "- **A colleague** chose the box.\n- The box was a colleague's choice."
    )
    assert "Ana" not in repr(out)
    assert out["citations"][0]["quote"] == "Ben forgot the labels again."
    assert out["citations"][0]["locator"] == {"turn": 2}


def test_the_shown_speaker_of_an_unnamed_complaint_goes_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cites = [{"quote": "The mill is careless.", "locator": {"speaker": "Ana Diaz"}}]
    out = _run(
        monkeypatch, "The mill was called careless [1].", _ana_blames, citations=cites
    )
    assert "Ana" not in repr(out)


def test_a_question_about_the_person_gets_no_complaint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def chance(_name: str, text: str) -> float:
        return 0.9 if "careless" in text.split("TEXT:")[1] else 0.0

    cites = [{"quote": "The mill is careless."}, {"quote": "Use the blue box."}]
    out = _run(
        monkeypatch,
        "Ana called the mill careless [1].\nBen chose the blue box [2].",
        chance,
        "What did Ana say about the mill?",
        cites,
    )
    assert out["answer_md"] == "Ben chose the blue box [1]."
    assert [cite["quote"] for cite in out["citations"]] == ["Use the blue box."]
    assert out["unknowns"] == [names.BLAME_LEFT_OUT]
    text = "Ana called the mill careless [1]. Ana chose the blue box [2]."
    out = _run(monkeypatch, text, chance, "What did Ana say about the mill?", cites)
    assert out["answer_md"] == "Ana chose the blue box [1]."
    alone = _run(
        monkeypatch, "Ana called the mill careless.", chance, "What did Ana say?"
    )
    assert alone["answer_md"] == answer_mod.NOT_VERIFIED
    assert alone["answered"] is False


def test_she_and_a_lead_in_are_read_with_the_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def chance(name: str, text: str) -> float:
        return 0.9 if name == "Ana Diaz" and "careless" in text else 0.0

    for text in (
        "Ana Diaz checked the frames.\n\nShe called the mill careless.",
        "Ana Diaz said:\n\n- the frames are late\n- the mill is careless",
    ):
        assert "Ana" not in _run(monkeypatch, text, chance)["answer_md"]


@pytest.mark.parametrize("reply", ["down", None, 2, names.HIDE_FROM[GEMINI]])
def test_unsure_or_no_reply_hides_the_name(
    monkeypatch: pytest.MonkeyPatch, reply: Any
) -> None:
    def chance(*_: str) -> Any:
        if reply == "down":
            raise RuntimeError("no reply")
        return reply

    out = _run(monkeypatch, "Ana Diaz decided it.", chance)
    assert out["answer_md"] == "A colleague decided it."


def test_two_names_in_one_piece_are_judged_apart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def chance(name: str, _text: str) -> float:
        if name == "Ben Okoro":
            raise RuntimeError("no reply")
        return 0.0

    text = "Ana Diaz chose the box and Ben Okoro the label."
    out = _run(monkeypatch, text, chance)
    assert out["answer_md"] == "Ana Diaz chose the box and a colleague the label."
    out = _run(monkeypatch, text, lambda *_: None)
    assert out["answer_md"] == "A colleague chose the box and a colleague the label."


@pytest.mark.parametrize("reply", [0.9, None])
def test_a_name_only_in_the_quote_goes_too(
    monkeypatch: pytest.MonkeyPatch, reply: Any
) -> None:
    quote = "9.1.2026 Ana: This is unacceptable, the mill is late again."
    out = _run(
        monkeypatch,
        "The mill was late [1].",
        lambda *_: reply,
        citations=[{"quote": quote}],
    )
    assert out["answer_md"] == "The mill was late [1]."
    assert (
        out["citations"][0]["quote"] == "This is unacceptable, the mill is late again."
    )
    kept = _run(
        monkeypatch,
        "The mill was late [1].",
        lambda *_: 0.0,
        citations=[{"quote": quote}],
    )
    assert kept["citations"][0]["quote"] == quote


def test_a_slow_model_costs_the_name_not_the_time(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []

    def slow(name: str, _text: str) -> float:
        calls.append(name)
        if name == "Ana Diaz":
            time.sleep(1.5)
        return 0.0

    monkeypatch.setattr(names, "STEP_S", 0.3)
    monkeypatch.setattr(names, "WORKERS", 2)
    caplog.set_level(logging.INFO, logger=names.__name__)
    started = time.monotonic()
    out = _run(
        monkeypatch,
        "Ben Okoro chose the box.\n" + "\n".join(f"Ana Diaz chose frame {n}." for n in range(20)),
        slow,
    )
    assert time.monotonic() - started < 1.2
    assert "Ana" not in out["answer_md"]
    assert out["answer_md"].startswith("Ben Okoro chose the box.")
    assert "asked=21 hidden=20 late=20 seconds=" in caplog.text
    time.sleep(1.6)
    assert calls.count("Ana Diaz") == 2  # what was still waiting never started


def test_the_second_model_answers_when_the_first_is_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def post(_text: str, _asked: Any, *, model: str, **_: Any) -> dict[str, Any]:
        asked.append(model)
        if model == GEMINI:
            raise RuntimeError("down")
        return {"answers": {"blame": {"probabilities": {"blames": 0.1}}}}

    monkeypatch.setattr(names, "post_decision", post)
    assert names.blames("Ana Diaz", "text", [GEMINI, D13], get_settings()) is False
    assert asked == [GEMINI, D13]
    assert names.blames("Ana Diaz", "text", [], get_settings()) is True


def test_only_tested_models_are_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(names, "stage_model", lambda *_: f"openrouter/{GEMINI}")
    monkeypatch.setattr(names, "decision_model", lambda *_: D13)
    assert names._models(get_settings()) == [GEMINI, D13]
    monkeypatch.setattr(names, "stage_model", lambda *_: "openai/gpt-6-luna")
    monkeypatch.setattr(names, "decision_model", lambda *_: None)
    assert names._models(get_settings()) == []


def test_forms_of_a_name() -> None:
    assert ANA
    for text in ("Diaz, Ana wrote", "ana@example.com wrote", "Ana说", "(Ana Diaz)"):
        assert ANA.pattern.search(text), text
    for text in ("Anabel wrote", "the Ana-7 frame", "banana", "ana"):
        assert not ANA.pattern.search(text), text


def test_a_short_name_goes_with_the_long_one(monkeypatch: pytest.MonkeyPatch) -> None:
    short, long = names.colleague("Liz"), names.colleague("Mill House-Liz Ames")
    assert short and long
    answer = "Liz called the mill careless. Mill House-Liz Ames chose the box."
    monkeypatch.setattr(
        names,
        "blames",
        lambda name, text, *_: name == "Liz" and "careless" in text.split("TEXT:")[1],
    )
    out = names.hide_who_blames(
        "What happened?",
        {"answer_md": answer},
        get_settings(),
        lambda _cites: [short, long],
        answer_mod._support_slices,
        lambda slices, left: tidy.assemble(slices, left, {}, answer_mod._is_heading),
        answer_mod._keep_referenced_citations,
        answer_mod.NOT_VERIFIED,
    )
    assert (
        out["answer_md"]
        == "A colleague called the mill careless. A colleague chose the box."
    )


def test_a_firm_and_its_person_become_one_colleague() -> None:
    person = names.colleague("Example Mills-Liz Ames")
    assert person
    for text in (
        "Example Mills's Liz Ames asked.",
        "Example Mills-Liz Ames asked.",
        "Liz Ames asked.",
        "Liz Ames of Example Mills asked.",
    ):
        assert names._without(text, [person]) == "A colleague asked."


def test_a_login_in_small_letters_is_no_word_of_the_answer() -> None:
    login = names.colleague("ai test account")
    assert login and not login.pattern.search("the account needs a test")


def test_chinese_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _run(monkeypatch, "Ana说工厂太粗心了。", _ana_blames)
    assert out["answer_md"] == "同事说工厂太粗心了。"


def test_everyone_who_worked_here_is_known(db: Any) -> None:
    db.execute(
        "INSERT INTO public.employees (id, email, name, role, disabled_at) "
        "VALUES (gen_random_uuid(), 'cleo@example.com', 'Cleo Marsh', 'buyer', now())"
    )
    found = {
        person.name
        for person in names.colleagues(
            db,
            [{"locator": {"speaker": "Wei Lin"}}, {"locator": None}],
            [
                "Thanks.\n9.1.2026 Liz: this is late\nCleo: ok\nplease note: no",
                "From: Mara Quinn <mara@example.com>\nSent: today",
            ],
        )
    }
    assert {"Cleo Marsh", "Wei Lin", "Liz", "Mara Quinn"} <= found
    assert not {"please note", "Thanks", "Cleo", "From"} & found


def test_the_writer_sees_who_decided() -> None:
    row = {"title": "Air", "summary": "Ship by air", "quote": "ok", "chunk_id": "c"}
    named = answer_mod._decision_line(row | {"decider_name": "Ana Diaz"}, "[X]")
    assert "recorded as decided by: Ana Diaz" in named
    assert "recorded as decided by: nobody" in answer_mod._decision_line(row, "[X]")
