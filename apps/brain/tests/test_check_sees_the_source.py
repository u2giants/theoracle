"""#520: the sentence check sees whose words a quote is, and whether a rule is approved."""

import json
from types import SimpleNamespace
from typing import Any

import pytest

from brain.answer import answer as answer_mod

MAIL = "11111111-1111-4111-8111-111111111111"
RULE = "22222222-2222-4222-8222-222222222222"
QUOTE = "Vendors must use the new certificate."


def _rule(status: str) -> dict[str, Any]:
    return {
        "source_id": RULE,
        "title": "Business rules: quotes",
        "quote": "A factory may send two quotes.",
        "locator": {"origin": "business_rules", "rule_status": status},
    }


def _prompts(
    monkeypatch: pytest.MonkeyPatch, sentence: str, cite: dict[str, Any], *, withheld: bool = False
) -> tuple[str, str]:
    """The check's and the rewrite's prompt for one sentence that fails its check."""
    seen: dict[str, str] = {}

    def reply(messages: list[dict[str, str]], _settings: Any) -> dict[str, Any]:
        prompt = messages[0]["content"]
        rewrite = 'Return JSON only:\n{"sentence"' in prompt
        seen.setdefault("rewrite" if rewrite else "check", prompt)
        content = json.dumps({"sentence": sentence} if rewrite else {"support": "not"})
        return {"choices": [{"message": {"content": content}}], "usage": {"total_tokens": 1}}

    def read_texts(result: dict[str, Any], _citations: Any) -> tuple[tuple[str, ...], tuple[str, ...]]:
        result["_open_sources"] = set() if withheld else {cite["source_id"]}
        return (), ()

    monkeypatch.setattr(answer_mod, "_post_flat", reply)
    monkeypatch.setattr(answer_mod, "_read_texts", read_texts)
    monkeypatch.setattr(answer_mod, "_check_calculations", lambda *_: (set(), set()))
    result: dict[str, Any] = {"answer_md": sentence, "citations": [cite], "unknowns": []}
    out = answer_mod._verify_support(result, SimpleNamespace(), {})  # type: ignore[arg-type]
    assert "_open_sources" not in out
    return seen["check"], seen["rewrite"]


def test_check_and_rewrite_see_the_title(monkeypatch: pytest.MonkeyPatch) -> None:
    cite = {"source_id": MAIL, "title": "Ross\n update", "quote": QUOTE, "locator": None}
    for prompt in _prompts(monkeypatch, "Ross vendors use the new certificate. [1]", cite):
        assert f"[Source: Ross update]\n{QUOTE}" in prompt


def test_a_private_title_never_reaches_the_rewrite(monkeypatch: pytest.MonkeyPatch) -> None:
    cite = {"source_id": MAIL, "title": "Ross update", "quote": QUOTE, "locator": None}
    check, rewrite = _prompts(monkeypatch, "Vendors use it. [1]", cite, withheld=True)
    assert f"[Source: Ross update]\n{QUOTE}" in check
    assert "Ross" not in rewrite
    assert QUOTE in rewrite


@pytest.mark.parametrize(
    ("status", "label"),
    [
        ("Proposed", "[PROPOSED POP RULE — NOT APPROVED]"),
        ("Settled", "[POP RULE — SETTLED]"),
        ("Historical", "[HISTORICAL POP RULE — NO LONGER IN FORCE]"),
    ],
)
@pytest.mark.parametrize("withheld", [True, False])
def test_both_see_whether_a_rule_is_approved(
    monkeypatch: pytest.MonkeyPatch, status: str, label: str, withheld: bool
) -> None:
    for prompt in _prompts(monkeypatch, "Two quotes are fine. [1]", _rule(status), withheld=withheld):
        assert f"{label}\nA factory may send two quotes." in prompt


def test_both_see_which_part_of_a_rule_is_open(monkeypatch: pytest.MonkeyPatch) -> None:
    cite = _rule("Settled")
    cite["quote"] = "Move forward to the next step, or back to the previous step."
    cite["locator"]["open_part"] = "Settled for moving forward; Proposed for moving back"
    for prompt in _prompts(monkeypatch, "Moving back is the rule. [1]", cite):
        assert "PARTLY SETTLED — Settled for moving forward; Proposed for moving back]\nMove" in prompt
        assert "[POP RULE — SETTLED" not in prompt


def test_the_rewrite_is_not_told_who_settled_a_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    cite = _rule("Settled")
    cite["locator"]["authority"] = "A. Owner, asked which cancel date counts when two lists disagree"
    check, rewrite = _prompts(monkeypatch, "Two quotes are fine. [1]", cite)
    assert "cancel date" in check
    assert "cancel date" not in rewrite
    assert "[POP RULE — SETTLED]\nA factory" in rewrite


def test_a_quote_without_a_title_stays_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    check, _rewrite = _prompts(monkeypatch, "They use it. [1]", {"source_id": MAIL, "quote": QUOTE})
    assert "[Source" not in check


def test_only_open_sources_may_be_named(monkeypatch: pytest.MonkeyPatch) -> None:
    class Pool:
        def connection(self) -> Any:
            import contextlib

            return contextlib.nullcontext()

    monkeypatch.setattr(answer_mod, "get_pool", Pool)
    monkeypatch.setattr(answer_mod, "withheld_texts", lambda *_: ([], {MAIL}))
    result: dict[str, Any] = {}
    answer_mod._read_texts(result, [{"source_id": MAIL}, {"source_id": RULE}])
    assert result["_open_sources"] == {RULE}


def test_a_rule_is_shown_under_its_section_heading(monkeypatch: pytest.MonkeyPatch) -> None:
    cite = _rule("Settled")
    cite["locator"]["heading_path"] = ["Workflow", "Early start", "Who decides"]
    for prompt in _prompts(monkeypatch, "Sales decides. [1]", cite):
        assert f"[Source: {cite['title']} › Early start › Who decides] [POP RULE" in prompt
    mail = {**cite, "locator": {"heading_path": ["Mail", "Other"]}}
    assert "Other" not in answer_mod._with_source(mail)
