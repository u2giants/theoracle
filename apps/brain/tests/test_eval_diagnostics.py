"""Offline checks for optional evaluation diagnostics."""

import json

import pytest

from brain.eval import run


@pytest.mark.parametrize("contents", [
    b"{", b"\xff", b'{"questions":{}}', b'{"questions":[{}]}',
    b'{"questions":[{"question":"q","hops":[{"hop":"h","required_source_titles":1}]}]}',
])
def test_bad_hop_file_is_optional(tmp_path, caplog, contents):
    path = tmp_path / "hops.json"
    path.write_bytes(contents)
    assert run.load_hops(path) == {}
    assert "Skipping multi-hop diagnostics" in caplog.text


@pytest.mark.parametrize(("candidates", "kept", "question", "expected"), [
    ([], [], "who knows?", (None, None, [])),
    (["A", "B"], ["A"], "  WHO   knows? ", (1.0, 0.5, [0.5])),
    (["A", "B"], [], "another question", (1.0, 0.0, [])),
    (["C"], ["C"], "who knows?", (0.0, 0.0, [0.0])),
])
def test_question_diagnostics(tmp_path, monkeypatch, candidates, kept, question, expected):
    hop = {"hop": "evidence", "required_source_titles": ["A", "B"]}
    path = tmp_path / "hops.json"
    path.write_text(json.dumps({"questions": [{"question": "Who knows?", "hops": [hop]}]}))
    answer = {
        "answer_md": "", "mode_used": "local", "citations": [],
        "retrieval_trace": {
            "candidates_retrieved": [{"title": title} for title in candidates],
            "items_kept_in_budget": [{"title": title} for title in kept],
        },
    }
    monkeypatch.setattr(run, "answer_question", lambda *args, **kwargs: answer)
    monkeypatch.setattr(run, "grade_answer", lambda *args: {
        "covered": [], "missing": [], "contradicted": [],
    })
    item = {
        "id": "1", "question": question, "expected_source_titles": ["A", "B"],
        "expected_points": [], "abstention": False,
    }
    result = run.evaluate_question(
        item, None, {"answer_fallback": 1}, hops=run.load_hops(path)
    )
    assert result["error"] is None
    assert (
        result["retrieval_recall"], result["budget_survival_recall"],
        [hop["budget_survival_recall"] for hop in result["hops"]],
    ) == expected


def test_question_with_model_fallback_is_not_graded(monkeypatch):
    def answer_with_fallback(_question, _mode, _history, _settings, usage, **_kwargs):
        usage["answer_fallback"] += 1
        return {"answer_md": "Backup answer", "mode_used": "local", "citations": []}

    def unexpected_grade(*args):
        pytest.fail("An answer with model fallback must not be graded")

    monkeypatch.setattr(run, "answer_question", answer_with_fallback)
    monkeypatch.setattr(run, "grade_answer", unexpected_grade)
    item = {
        "id": "1", "question": "Who knows?", "expected_source_titles": [],
        "expected_points": [], "abstention": False,
    }
    result = run.evaluate_question(item, None, {"answer_fallback": 1})
    assert result["error"] == "answer provider failed and model fallback was selected"
