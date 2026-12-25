"""#520 E5: stored flows are read as a process or one job, then shown in order."""

from __future__ import annotations

import json
from typing import Any

import pytest
from flow_seed import make_flow, source

from brain import flow_understanding as fu
from brain.config import get_settings


class FakeModel:
    def __init__(self, *replies: dict[str, Any] | str) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []

    def __call__(self, messages: list[dict[str, Any]], settings: Any) -> dict[str, Any]:
        self.prompts.append(messages[-1]["content"])
        reply = self.replies.pop(0)
        content = reply if isinstance(reply, str) else json.dumps(reply)
        return {"choices": [{"message": {"content": content}}]}


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()

    def install(*replies: dict[str, Any] | str) -> FakeModel:
        fake = FakeModel(*replies)
        monkeypatch.setattr(fu, "_post_chat", fake)
        return fake

    return install


def _approval(db: Any, **kw: Any) -> dict[str, Any]:
    return make_flow(
        db,
        "Licensor approval",
        [
            {"name": "Send item 123 artwork", "performer": "Designer", "system": "PLM"},
            {"name": "Send artwork to licensor", "performer": "Designer"},
            {"name": "Licensor reviews", "decision": "Approved?"},
            {"name": "Fix and resend", "performer": "Designer", "branch_of": 3},
        ],
        understood=False,
        **kw,
    )


APPROVAL_REPLY = {
    "scope": "process",
    "reason": "Done for every licensed item.",
    "trigger": "Artwork is ready",
    "outcome": "Licensor approval recorded",
    "steps": [
        {"name": "Send artwork to the licensor", "from_steps": ["s1", "s2"],
         "performer": "a1", "system": "y1"},
        {"name": "Chase the licensor", "from_steps": ["s99"]},
        {"name": "Licensor decides", "from_steps": ["s3"], "performer": "a1",
         "decision": "Approved?"},
        {"name": "Fix and resend", "from_steps": ["s4"], "performer": "a1: Designer",
         "branch_of": 3, "branch_label": "No"},
    ],
}


def test_process_steps_are_joined_grounded_and_ordered(db: Any, model: Any) -> None:
    flow = _approval(db)
    fake = model(APPROVAL_REPLY)
    # Out of time before the first one: nothing is sent and it stays waiting.
    assert fu.understand_flows(seconds=0)["waiting"] == 1
    stats = fu.understand_flows()
    assert stats == {"read": 1, "process": 1, "case": 0, "dropped_steps": 1, "failed": 0, "waiting": 0}
    assert '"by": "a1: Designer"' in fake.prompts[0]
    [main] = fu.load_main_flows(db)
    assert [s["name"] for s in main["steps"]] == [
        "Send artwork to the licensor", "Licensor decides", "Fix and resend",
    ]
    first, decide, fix = main["steps"]
    assert first["performer"]["name"] == "Designer" and first["system"]["name"] == "PLM"
    # No collected step says who decides, so the model's claim is not kept.
    assert decide["performer"] is None
    # The invented step 2 was dropped; the branch still points at the decision.
    assert fix["branch_of"] == decide["n"] == 2
    assert [s["id"] for s in first["sources"]] == [flow["source"]]
    # #1920: a question loads only its own processes, and none when it has none.
    assert fu.load_main_flows(db, flow_ids=[main["id"]]) == [main]
    assert fu.load_main_flows(db, flow_ids=[]) == []


def test_one_job_is_a_case_and_never_shown_as_a_process(db: Any, model: Any) -> None:
    _approval(db)
    model({"scope": "case", "reason": "One item only.", "steps": APPROVAL_REPLY["steps"]})
    assert fu.understand_flows()["case"] == 1
    assert fu.load_main_flows(db) == []
    assert db.execute("SELECT scope_reason FROM cmap.process_flow").fetchone()[0] == "One item only."


def test_read_again_only_when_changed_and_not_every_time(db: Any, model: Any) -> None:
    flow = _approval(db)
    fake = model(APPROVAL_REPLY, APPROVAL_REPLY)
    fu.understand_flows()
    assert fu.understand_flows()["read"] == 0

    # Same steps under new evidence ids (a source was re-read): no model call.
    [new_id] = db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote, "
        "entity_id) SELECT chunk_id, entity_type, surface_name, normalized_name, quote, entity_id "
        "FROM cmap.mention WHERE id = %s RETURNING id::text",
        (flow["steps"][2]["evidence_ids"][0],),
    ).fetchone()
    db.execute(
        "UPDATE cmap.flow_step SET evidence_relation_ids = ARRAY[%s]::uuid[] "
        "WHERE flow_id = %s AND ordinal = 3",
        (new_id, flow["id"]),
    )
    db.execute("UPDATE cmap.process_flow SET version = version + 1")
    db.commit()
    assert fu.understand_flows()["read"] == 0
    stored = db.execute("SELECT main_steps FROM cmap.process_flow").fetchone()[0]
    assert stored[1]["evidence_ids"] == [new_id]

    # A changed flow waits a week, then is read again.
    db.execute("UPDATE cmap.flow_step SET output = 'approved' WHERE ordinal = 3")
    db.execute("UPDATE cmap.process_flow SET version = version + 1")
    db.commit()
    assert fu.understand_flows()["read"] == 0
    db.execute("UPDATE cmap.process_flow SET understood_at = now() - interval '8 days'")
    db.commit()
    assert fu.understand_flows()["read"] == 1
    assert len(fake.prompts) == 2


def test_one_bad_reply_is_counted_and_a_dead_model_fails_the_job(db: Any, model: Any) -> None:
    _approval(db)
    make_flow(db, "Sample request", [{"name": "Ask factory"}], understood=False)
    model("{}", {"scope": "case", "reason": "One request."})
    stats = fu.understand_flows()
    assert (stats["read"], stats["failed"]) == (1, 1)
    db.execute("UPDATE cmap.process_flow SET understood_version = NULL, understood_at = NULL, "
               "understood_hash = NULL")
    db.commit()
    model("{}", "{}")
    with pytest.raises(fu.FlowUnderstandingError, match="no flow could be read"):
        fu.understand_flows()


def test_withdrawn_and_hidden_sources_leave_the_process(db: Any) -> None:
    hidden = source(db, "Private note")
    db.execute("UPDATE cmap.source SET visibility_scope = 'restricted' WHERE id = %s", (hidden,))
    flow = make_flow(
        db,
        "Order entry",
        [
            {"name": "Check the order", "decision": "Complete?", "source_id": hidden},
            {"name": "Enter the order", "branch_of": 1},
        ],
    )
    [main] = fu.load_main_flows(db)
    assert [(s["name"], s["branch_of"]) for s in main["steps"]] == [("Enter the order", None)]
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (flow["source"],))
    assert fu.load_main_flows(db) == []


def test_the_file_switch_hides_a_step_from_readers_not_from_stored_findings(db: Any) -> None:
    """#2047: turning it on must not clear a stored gap or finding."""
    from brain.gaps import find_gaps

    flow = make_flow(db, "Order entry", [{"name": "Check the order"}, {"name": "Enter it"}])
    db.execute(
        "UPDATE cmap.source SET origin = 'email', provider_item_type = 'attachment' "
        "WHERE id = %s",
        (flow["source"],),
    )
    stored = fu.load_main_flows(db, unchecked_files=True)
    gaps = [g.key for g in find_gaps(db)]
    assert gaps and fu.load_main_flows(db) == stored
    db.execute("UPDATE cmap.worker_setting SET hide_unchecked_files = true")  # rolled back
    assert fu.load_main_flows(db) == []
    assert fu.load_main_flows(db, unchecked_files=True) == stored
    assert [g.key for g in find_gaps(db)] == gaps


def test_flow_pages_api(db: Any, client: Any, user_headers: dict[str, str]) -> None:
    flow = make_flow(
        db,
        "Artwork design",
        [{"name": "Draw", "performer": "Designer"}, {"name": "Check"}],
        trigger="Concept chosen",
        outcome="Submission to licensor",
    )
    make_flow(db, "Licensor submission", [{"name": "Submit"}])
    make_flow(db, "One sample", [{"name": "Send it"}], understood=False)
    for path in ("/flows", "/flows/company", f"/flows/{flow['id']}"):
        assert client.get(path).status_code == 401
    body = client.get("/flows", headers=user_headers).json()
    assert {f["title"]: f["steps_without_performer"] for f in body["flows"]} == {
        "Artwork design": 1, "Licensor submission": 1,
    }
    assert body["not_read_yet"] == 1 and body["single_jobs"] == 0
    one = client.get(f"/flows/{flow['id']}", headers=user_headers).json()["flow"]
    assert [s["name"] for s in one["steps"]] == ["Draw", "Check"]
    chain = client.get("/flows/company", headers=user_headers).json()
    links = {(k["from"], k["to"]): k["known"] for k in chain["links"]}
    assert links[("design", "licensor_concept")] is True
    assert links[("packaging", "purchase_order")] is False
    missing = client.get("/flows/00000000-0000-4000-8000-00000000dead", headers=user_headers)
    assert missing.status_code == 404
