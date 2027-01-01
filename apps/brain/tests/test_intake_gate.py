"""Step 1.5: gate slicing, verdict rule and probe arithmetic (no live calls)."""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock

import httpx
import psycopg
import pytest

from brain import decisions, seats
from brain.config import Settings
from brain.intake import gate
from brain.llm_batch import BatchResult


@pytest.fixture(scope="session", autouse=True)
def _brain_env() -> None:
    """No database needed."""


@pytest.fixture(autouse=True)
def _clean_cmap() -> None:
    """Nothing here truncates tables."""


CHAT = ("chatter", {"chatter": 0.97})
WORK = ("process", {"process": 0.8, "chatter": 0.1})


def test_slices_respect_message_boundaries_and_limit() -> None:
    msgs = ["word " * 100] * 40
    out = gate.slices(msgs, limit=1500)
    assert all(gate.count_tokens(s) <= 1500 for s in out)
    assert sum(s.count("word") for s in out) == 4000


def test_huge_thread_sliced_and_capped() -> None:
    out = gate.slices(["word " * 5000], limit=1500)
    assert len(out) == 1 and gate.count_tokens(out[0]) <= 1600


def test_dropped_only_when_every_slice_is_chatter() -> None:
    assert gate.thread_verdict([CHAT, CHAT], 0.9) == "dropped"
    assert gate.thread_verdict([CHAT, WORK], 0.9) == "kept"
    assert gate.thread_verdict([("chatter", {"chatter": 0.85})], 0.9) == "kept"
    assert gate.thread_verdict([], 0.9) == "kept"
    with pytest.raises(ValueError):
        gate.thread_verdict([CHAT], 0.8)


def test_probe_respects_call_cap_and_weights_by_origin() -> None:
    threads = [
        {"origin": "email", "thread_key": f"e{i}", "messages": ["hi"], "tokens": 100}
        for i in range(10)
    ]
    probed, calls = gate.run_probe(threads, lambda s: CHAT, max_calls=4)
    assert calls == 4 and len(probed) == 4
    share, per = gate.predicted_drop_share(
        probed, {"email": 1000, "clickup": 1000}, 0.9
    )
    assert per == {"email": 1.0, "clickup": 0.0} and share == 0.5


def test_sample_covers_each_origin() -> None:
    threads = [
        {"origin": o, "thread_key": f"{o}{i}", "tokens": i}
        for o, n in (("email", 500), ("clickup", 20))
        for i in range(n)
    ]
    s = gate.sample(threads, 100)
    assert sum(1 for t in s if t["origin"] == "clickup") == 20
    assert len({t["thread_key"] for t in s}) == len(s)


def test_metadata_header_and_prompt_contract() -> None:
    items = [
        {
            "author_ref": "vendor@disney.com",
            "body_text": "OPA submission approved.",
            "raw": {
                "from": {"emailAddress": {"address": "vendor@disney.com"}},
                "internetMessageHeaders": [
                    {"name": "Auto-Submitted", "value": "auto-generated"}
                ],
            },
        },
        {
            "author_ref": "eparkin@popcre.com",
            "body_text": "Thanks, proceeding with factory.",
            "raw": {"from": {"emailAddress": {"address": "eparkin@popcre.com"}}},
        },
    ]
    hdr = gate.thread_metadata_header("email", "RE: OPA Approval", items)
    assert hdr["sender_mix"] == "mixed_internal_external"
    assert hdr["employee_replied"] is True
    assert hdr["external_domains"] == ["disney.com"]
    assert hdr["portal_template_domain"] == "disney.com"
    assert hdr["has_automated_headers"] is True

    prompt = gate.build_gate_prompt(
        hdr, gate.gate_slices([i["body_text"] for i in items])
    )
    assert "disney.com" in prompt
    assert "OPA submission approved." in prompt


def test_designflow_portal_thread_metadata_and_employee_reply() -> None:
    """#700 finding 6: bare @designflow.app portal alerts are external portal mail, not employee replies."""
    portal_only = [
        {
            "author_ref": "feedback@designflow.app",
            "body_text": "Concept stage feedback for SKU D3652.",
            "raw": {"from": {"emailAddress": {"address": "feedback@designflow.app"}}},
        },
        {
            "author_ref": "licensing@designflow.app",
            "body_text": "Pre-production stage update for SKU D3652.",
            "raw": {"from": {"emailAddress": {"address": "licensing@designflow.app"}}},
        },
    ]
    hdr = gate.thread_metadata_header(
        "email", "DesignFlow Licensing Feedback", portal_only
    )
    assert hdr["sender_mix"] == "external_multi"
    assert hdr["employee_replied"] is False
    assert hdr["external_domains"] == ["designflow.app"]
    assert hdr["portal_template_domain"] == "designflow.app"

    with_employee = [
        portal_only[0],
        {
            "author_ref": "eparkin@popcre.com",
            "body_text": "New company rule: always copy QA on licensor portal rejections.",
            "raw": {"from": {"emailAddress": {"address": "eparkin@popcre.com"}}},
        },
    ]
    hdr_reply = gate.thread_metadata_header(
        "email", "RE: DesignFlow Licensing Feedback", with_employee
    )
    assert hdr_reply["sender_mix"] == "mixed_internal_external"
    assert hdr_reply["employee_replied"] is True
    assert hdr_reply["portal_template_domain"] == "designflow.app"


def test_build_gate_prompt_single_pass_substitution() -> None:
    """#700 finding 7: literal tokens in untrusted title or body are not re-substituted."""
    hdr = {
        "origin": "email",
        "title": "Subject containing {{thread_text}} token",
        "item_count": 1,
        "sender_mix": "external_1msg",
        "employee_replied": False,
        "external_domains": ["example.test"],
        "portal_template_domain": None,
        "has_automated_headers": False,
    }
    body = r"Body mentions {{metadata_json}} and \1 regex escape."
    prompt = gate.build_gate_prompt(hdr, [body])
    assert '"title": "Subject containing {{thread_text}} token"' in prompt
    assert prompt.count(body) == 1


def test_main_run_enforces_spend_cap_before_gating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#700 finding 4: --run must enforce intake_spend_cap before calling gate_pending_threads."""
    from brain.config import get_settings

    monkeypatch.delenv("BRAIN_INTAKE_MAX_USD", raising=False)
    get_settings.cache_clear()
    monkeypatch.setattr(
        gate,
        "gate_pending_threads",
        lambda *a, **k: pytest.fail(
            "gate_pending_threads must not run without spend cap"
        ),
    )
    try:
        with pytest.raises(RuntimeError, match="BRAIN_INTAKE_MAX_USD"):
            gate.main(["--run"])
    finally:
        get_settings.cache_clear()


def test_parse_and_decide_thread_verdict_guards() -> None:
    parsed = gate.parse_gate_response(
        '```json\n{"category":"drop_marketing_auto","has_process_rule_or_role":false,'
        '"has_operational_problem_or_decision":false,"is_automated_or_bulk_template":true,'
        '"employee_substantively_engaged":true,"confidence":0.82,"reason":"Promo"}\n```'
    )
    # Forwarded marketing with employee reply and confidence < 0.90 is protected as transactional_routine.
    assert gate.decide_thread_verdict(parsed, {"employee_replied": True}) == (
        "kept",
        "transactional_routine",
    )
    assert gate.decide_thread_verdict(parsed, {"employee_replied": False}) == (
        "dropped",
        "drop_marketing_auto",
    )

    # drop_irrelevant_internal requires confidence >= 0.70 and no process/problem flags.
    low_conf = dict(parsed, category="drop_irrelevant_internal", confidence=0.65)
    assert gate.decide_thread_verdict(low_conf, {}) == ("kept", "transactional_routine")
    has_rule = dict(
        parsed,
        category="drop_irrelevant_internal",
        confidence=0.95,
        has_process_rule_or_role=True,
    )
    assert gate.decide_thread_verdict(has_rule, {}) == ("kept", "transactional_routine")
    clean_drop = dict(parsed, category="drop_irrelevant_internal", confidence=0.88)
    assert gate.decide_thread_verdict(clean_drop, {}) == (
        "dropped",
        "drop_irrelevant_internal",
    )


@pytest.mark.parametrize(
    ("seat_model", "global_model", "expected_model", "decision_status"),
    [
        ("openai/gpt-6", "liquid/d1.3-ultra", "openai/gpt-6", None),
        (None, "liquid/d1.3-ultra", "liquid/d1.3-ultra", 200),
        ("liquid/d1.3-ultra", None, "liquid/d1.3-ultra", 200),
        ("liquid/d1.3-ultra", "liquid/d1.3-ultra", "liquid/d1.3-ultra", 200),
        (None, "liquid/d1.3-ultra", "liquid/d1.3-ultra", 503),
    ],
    ids=[
        "batch-seat",
        "empty-seat",
        "decision-seat-only",
        "matching-seat",
        "decision-retry-fails",
    ],
)
def test_gate_pending_threads_model_routing(
    monkeypatch: pytest.MonkeyPatch,
    seat_model: str | None,
    global_model: str | None,
    expected_model: str,
    decision_status: int | None,
) -> None:
    settings = Settings(
        brain_decision_model=global_model,
        brain_intake_gate_model=None,
        brain_message_relations_model=None,
        brain_frontier_model=None,
        brain_intake_gate_batch_enabled=True,
        brain_intake_gate_flex=False,
        openrouter_api_key="test-openrouter-key",
        brain_openai_api_key="test-openai-key",
    )
    configured_seats = {"intake_gate": seat_model} if seat_model else {}
    monkeypatch.setattr(seats, "_effective_seats", lambda _: configured_seats)
    candidate = {
        "origin": "email",
        "thread_key": "test-thread",
        "title": "QA check",
        "items": [
            {
                "author_ref": "employee@popcre.com",
                "body_text": "QA sign-off is required.",
            }
        ],
    }
    load_candidates = Mock(return_value=[candidate])
    monkeypatch.setattr(gate, "_load_gate_candidates", load_candidates)
    payload = {
        "category": "knowledge",
        "confidence": 0.95,
        "has_process_rule_or_role": True,
        "has_operational_problem_or_decision": False,
        "is_automated_or_bulk_template": False,
        "employee_substantively_engaged": True,
        "reason": "QA sign-off rule",
    }
    batch = Mock(
        return_value={"t0": BatchResult(custom_id="t0", status="ok", payload=payload)}
    )
    post = Mock(
        return_value=httpx.Response(
            decision_status or 200,
            json={"answers": {"category": {"choice": "knowledge", "confidence": 0.95}}},
        )
    )
    sync = Mock(side_effect=AssertionError("unexpected synchronous chat call"))
    monkeypatch.setattr(gate, "BATCH_MIN_THREADS", 1)
    monkeypatch.setattr(gate, "submit_and_wait_batch", batch)
    monkeypatch.setattr(gate, "_gate_sync_one", sync)
    monkeypatch.setattr(decisions.httpx, "post", post)
    monkeypatch.setattr(decisions, "_RETRY_BACKOFF_SECONDS", 0)

    conn = Mock()
    stats = gate.gate_pending_threads(conn, settings, recheck_prompt=True)

    sync.assert_not_called()
    if decision_status is None:
        post.assert_not_called()
        assert batch.call_count == 1
        assert batch.call_args.args[0] == expected_model
    else:
        batch.assert_not_called()
        assert [call.kwargs["json"]["model"] for call in post.call_args_list] == [
            expected_model
        ] * (2 if decision_status == 503 else 1)
    if decision_status == 503:
        assert stats["errors"] == 1
        assert stats["judged"] == 0
        conn.execute.assert_not_called()
    else:
        assert stats["errors"] == 0
        assert stats["judged"] == 1
        assert conn.execute.call_count == 1
        written = conn.execute.call_args.args[1]
        assert written[5] == expected_model
        assert written[3] == load_candidates.call_args.kwargs["prompt_hash"]
        assert load_candidates.call_args.kwargs["recheck_prompt"] is True
        if decision_status is None:
            assert written[3] == gate.gate_prompt_hash()
        else:
            assert written[3] != gate.gate_prompt_hash()
            load_candidates.return_value = []
            gate.gate_pending_threads(conn, settings, recheck_prompt=True)
            assert load_candidates.call_args.kwargs["prompt_hash"] == written[3]
            monkeypatch.setitem(
                gate.GATE_DECISION_CRITERIA, "knowledge", "Updated criteria."
            )
            gate.gate_pending_threads(conn, settings, recheck_prompt=True)
            assert load_candidates.call_args.kwargs["prompt_hash"] != written[3]


def test_gate_pending_threads_batch_and_db_persistence(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.config import get_settings
    from brain.migrate import migrate

    migrate()
    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")
    for idx in range(20):
        key = f"th-{idx:02d}"
        db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, title) "
            "VALUES ('email', %s, %s)",
            (key, f"Subject {idx}"),
        )
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, "
            "sent_at, body_text, raw, content_hash) "
            "VALUES ('email', %s, %s, 'eparkin@popcre.com', now(), %s, "
            '\'{"from": {"emailAddress": {"address": "eparkin@popcre.com"}}}\'::jsonb, \'h\')',
            (f"m-{idx}", key, "Disney approved SKU 123 and CAD was received today."),
        )
    db.commit()

    def _fake_batch(model: str, items: Any, **kwargs: Any) -> dict[str, BatchResult]:
        assert model == "openai/gpt-5.2"
        out: dict[str, BatchResult] = {}
        for pos, it in enumerate(items):
            if pos == 0:
                cat = "knowledge"
            elif pos == 1:
                cat = "transactional_routine"
            elif pos == 2:
                cat = "drop_marketing_auto"
            else:
                cat = "drop_irrelevant_internal"
            out[it.custom_id] = BatchResult(
                custom_id=it.custom_id,
                status="ok",
                payload={
                    "category": cat,
                    "has_process_rule_or_role": cat == "knowledge",
                    "has_operational_problem_or_decision": cat == "knowledge",
                    "is_automated_or_bulk_template": cat == "drop_marketing_auto",
                    "employee_substantively_engaged": cat == "knowledge",
                    "confidence": 0.95,
                    "reason": f"classified as {cat}",
                },
            )
        return out

    monkeypatch.setattr(gate, "submit_and_wait_batch", _fake_batch)
    monkeypatch.setenv("BRAIN_INTAKE_GATE_MODEL", "openai/gpt-5.2")
    monkeypatch.setenv("BRAIN_INTAKE_GATE_FLEX", "false")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    get_settings.cache_clear()
    try:
        stats = gate.gate_pending_threads(db, get_settings())
    finally:
        get_settings.cache_clear()

    assert stats["judged"] == 20
    assert stats["kept"] == 2
    assert stats["dropped"] == 18
    rows = dict(
        db.execute(
            "SELECT thread_key, verdict || ':' || COALESCE(tier, '') "
            "FROM cmap.intake_thread WHERE thread_key IN ('th-00', 'th-01', 'th-02', 'th-03')"
        ).fetchall()
    )
    assert rows == {
        "th-00": "kept:knowledge",
        "th-01": "kept:transactional_routine",
        "th-02": "dropped:drop_marketing_auto",
        "th-03": "dropped:drop_irrelevant_internal",
    }


def test_recheck_excludes_deterministic_too_short_drops(db: Any) -> None:
    """#700 finding 1: --recheck must not re-gate threads dropped by clean.py as too_short."""
    from brain.migrate import migrate

    migrate()
    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, title, verdict, gate_scores, gate_prompt_hash) "
        "VALUES "
        "('email', 'th-short', 'Short', 'dropped', '{\"rule\": \"too_short\"}'::jsonb, NULL), "
        "('email', 'th-stale', 'Stale', 'dropped', '{\"category\": \"drop_irrelevant_internal\"}'::jsonb, 'old-hash')"
    )
    for ext, key, body in (
        ("m-short", "th-short", "ok"),
        (
            "m-stale",
            "th-stale",
            "Updated workflow rule for factory packaging sign-off.",
        ),
    ):
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, "
            "sent_at, body_text, raw, content_hash) "
            "VALUES ('email', %s, %s, 'eparkin@popcre.com', now(), %s, '{}'::jsonb, 'h')",
            (ext, key, body),
        )
    db.commit()

    candidates = gate._load_gate_candidates(
        db, recheck_prompt=True, prompt_hash=gate.gate_prompt_hash()
    )
    assert [c["thread_key"] for c in candidates] == ["th-stale"]


def test_gate_limit_counts_only_threads_with_text(db: Any) -> None:
    """#768: empty pending threads must not fill the per-run LIMIT."""
    from brain.migrate import migrate

    migrate()
    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")
    for key in ("th-a-empty", "th-b-empty", "th-c-text"):
        db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, title, started_at) "
            "VALUES ('email', %s, 'S', now() - interval '1 day' * %s)",
            (key, {"th-a-empty": 3, "th-b-empty": 2, "th-c-text": 1}[key]),
        )
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, "
        "sent_at, body_text, raw, content_hash) "
        "VALUES ('email', 'm-c', 'th-c-text', 'eparkin@popcre.com', now(), "
        "'Factory packaging sign-off rule.', '{}'::jsonb, 'h'), "
        "('email', 'm-b', 'th-b-empty', 'eparkin@popcre.com', now(), '', '{}'::jsonb, 'h')"
    )
    db.commit()

    candidates = gate._load_gate_candidates(db, limit=1)
    assert [c["thread_key"] for c in candidates] == ["th-c-text"]


def test_gate_pending_threads_sync_fallback_error_counting(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#700 finding 5: count errors only when sync fallback also fails, never double-count."""
    from brain.config import get_settings
    from brain.migrate import migrate

    migrate()
    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")
    for idx in range(20):
        key = f"err-{idx:02d}"
        db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, title) "
            "VALUES ('email', %s, %s)",
            (key, f"Subject {idx}"),
        )
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, "
            "sent_at, body_text, raw, content_hash) "
            "VALUES ('email', %s, %s, 'eparkin@popcre.com', now(), %s, "
            '\'{"from": {"emailAddress": {"address": "eparkin@popcre.com"}}}\'::jsonb, \'h\')',
            (f"em-{idx}", key, "Production team confirmed licensor approval rule."),
        )
    db.commit()

    ok_payload = {
        "category": "knowledge",
        "has_process_rule_or_role": True,
        "has_operational_problem_or_decision": False,
        "is_automated_or_bulk_template": False,
        "employee_substantively_engaged": True,
        "confidence": 0.95,
        "reason": "knowledge",
    }

    def _fake_batch(model: str, items: Any, **kwargs: Any) -> dict[str, BatchResult]:
        del model, kwargs
        out: dict[str, BatchResult] = {}
        for pos, it in enumerate(items):
            if pos in (0, 1):
                out[it.custom_id] = BatchResult(
                    custom_id=it.custom_id,
                    status="error",
                    payload=None,
                    error="batch item failed",
                )
            else:
                out[it.custom_id] = BatchResult(
                    custom_id=it.custom_id, status="ok", payload=ok_payload
                )
        return out

    def _fake_sync(
        cid: str, prompt: str, model: str, settings: Any
    ) -> tuple[str, dict[str, Any]]:
        del prompt, model, settings
        if cid == "t1":
            raise gate.IntakeGateError("sync retry also failed")
        return cid, ok_payload

    monkeypatch.setattr(gate, "submit_and_wait_batch", _fake_batch)
    monkeypatch.setattr(gate, "_gate_sync_one", _fake_sync)
    monkeypatch.setenv("BRAIN_INTAKE_GATE_MODEL", "openai/gpt-5.2")
    monkeypatch.setenv("BRAIN_INTAKE_GATE_FLEX", "false")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    get_settings.cache_clear()
    try:
        stats = gate.gate_pending_threads(db, get_settings())
    finally:
        get_settings.cache_clear()

    assert stats["judged"] == 19
    assert stats["errors"] == 1
    verdicts = dict(
        db.execute(
            "SELECT thread_key, verdict FROM cmap.intake_thread "
            "WHERE thread_key IN ('err-00', 'err-01')"
        ).fetchall()
    )
    assert verdicts == {"err-00": "kept", "err-01": "pending"}


def test_gate_one_failed_verdict_save_keeps_the_others(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import psycopg

    from brain.config import get_settings
    from brain.migrate import migrate

    migrate()
    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")
    for idx in range(20):
        key = f"tk-{idx:02d}"
        db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, title) "
            "VALUES ('email', %s, 'Subject')",
            (key,),
        )
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, "
            "sent_at, body_text, raw, content_hash) VALUES ('email', %s, %s, "
            "'a@popcre.com', now(), 'Licensor approved the concept today.', '{}'::jsonb, 'h')",
            (f"mk-{idx}", key),
        )
    db.commit()

    def _fake_batch(model: str, items: Any, **kwargs: Any) -> dict[str, BatchResult]:
        return {
            it.custom_id: BatchResult(
                custom_id=it.custom_id,
                status="ok",
                payload={
                    "category": "knowledge",
                    "has_process_rule_or_role": True,
                    "has_operational_problem_or_decision": True,
                    "is_automated_or_bulk_template": False,
                    "employee_substantively_engaged": True,
                    "confidence": 0.9,
                    "reason": "knowledge",
                },
            )
            for it in items
        }

    real_save = gate._save_verdict

    def _save(conn: Any, cand: dict[str, Any], *args: Any) -> None:
        if cand["thread_key"] == "tk-05":  # stuck behind another writer's lock
            raise psycopg.errors.QueryCanceled("statement timeout")
        real_save(conn, cand, *args)

    monkeypatch.setattr(gate, "submit_and_wait_batch", _fake_batch)
    monkeypatch.setattr(gate, "_save_verdict", _save)
    monkeypatch.setenv("BRAIN_INTAKE_GATE_MODEL", "openai/gpt-5.2")
    monkeypatch.setenv("BRAIN_INTAKE_GATE_FLEX", "false")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    get_settings.cache_clear()
    try:
        stats = gate.gate_pending_threads(db, get_settings())
    finally:
        get_settings.cache_clear()

    assert stats["judged"] == 19 and stats["errors"] == 1
    rows = dict(
        db.execute("SELECT thread_key, verdict FROM cmap.intake_thread").fetchall()
    )
    db.commit()
    assert rows["tk-05"] == "pending"
    assert sum(v == "kept" for v in rows.values()) == 19


def test_gate_run_is_bounded_when_no_limit_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        brain_intake_gate_model="openai/gpt-5.2",
        brain_openai_api_key="test-openai-key",
    )
    monkeypatch.setattr(seats, "_effective_seats", lambda _: {})
    load = Mock(return_value=[])
    monkeypatch.setattr(gate, "_load_gate_candidates", load)
    conn = Mock()
    gate.gate_pending_threads(conn, settings)
    assert load.call_args.kwargs["limit"] == gate.GATE_MAX_THREADS_PER_RUN
    gate.gate_pending_threads(conn, settings, limit=7)
    assert load.call_args.kwargs["limit"] == 7


def test_gate_runs_on_flex_and_leaves_failures_pending(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Owner ruling 2026-12-08 (#768): sorting uses flex, saves each verdict as it
    lands, and a failed item stays pending for the next run, never full price."""
    from brain.config import get_settings
    from brain.migrate import migrate

    migrate()
    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")
    for idx in range(3):
        key = f"fx-{idx}"
        db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, title) "
            "VALUES ('email', %s, 'Subject')",
            (key,),
        )
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, "
            "sent_at, body_text, raw, content_hash) VALUES ('email', %s, %s, "
            "'a@popcre.com', now(), 'Licensor approved the concept today.', '{}'::jsonb, 'h')",
            (f"mf-{idx}", key),
        )
    db.commit()
    payload = {
        "category": "knowledge",
        "has_process_rule_or_role": True,
        "has_operational_problem_or_decision": True,
        "is_automated_or_bulk_template": False,
        "employee_substantively_engaged": True,
        "confidence": 0.9,
        "reason": "knowledge",
    }
    saved_before_next: list[int] = []

    def _fake_flex(model: str, items: Any, *, on_result: Any, **kwargs: Any) -> dict:
        assert model == "openai/gpt-5.2"
        out = {}
        for pos, it in enumerate(items):
            res = (
                BatchResult(
                    custom_id=it.custom_id,
                    status="error",
                    payload=None,
                    error="flex 429",
                )
                if pos == 0
                else BatchResult(custom_id=it.custom_id, status="ok", payload=payload)
            )
            out[it.custom_id] = res
            on_result(res)
            # A second connection sees only what production committed itself.
            with psycopg.connect(get_settings().database_url) as other:
                saved_before_next.append(
                    other.execute(
                        "SELECT count(*) FROM cmap.intake_thread WHERE verdict = 'kept'"
                    ).fetchone()[0]
                )
        return out

    def _no_batch(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("batch must not run when flex is on")

    def _no_sync(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a failed flex item must not retry at full price")

    monkeypatch.setattr(gate, "run_flex", _fake_flex)
    monkeypatch.setattr(gate, "submit_and_wait_batch", _no_batch)
    monkeypatch.setattr(gate, "_gate_sync_one", _no_sync)
    monkeypatch.setattr(gate, "BATCH_MIN_THREADS", 1)
    monkeypatch.setenv("BRAIN_INTAKE_GATE_MODEL", "openai/gpt-5.2")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    get_settings.cache_clear()
    try:
        stats = gate.gate_pending_threads(db, get_settings())
    finally:
        get_settings.cache_clear()

    assert stats["judged"] == 2 and stats["errors"] == 1
    assert saved_before_next == [0, 1, 2]
    rows = dict(
        db.execute("SELECT thread_key, verdict FROM cmap.intake_thread").fetchall()
    )
    db.commit()
    assert sorted(rows.values()) == ["kept", "kept", "pending"]


def test_gate_flex_credit_exhausted_falls_back_via_sync_chain(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When flex hits credit_balance_exhausted and Straitly fallback exists, gate
    retries only those credit-failed items through _gate_sync_one."""
    from brain.config import get_settings
    from brain.migrate import migrate

    migrate()
    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")
    for idx in range(2):
        key = f"fxc-{idx}"
        db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, title) "
            "VALUES ('email', %s, 'Subject')",
            (key,),
        )
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, "
            "sent_at, body_text, raw, content_hash) VALUES ('email', %s, %s, "
            "'a@popcre.com', now(), 'Licensor approved the concept today.', '{}'::jsonb, 'h')",
            (f"mfc-{idx}", key),
        )
    db.commit()
    payload = {
        "category": "knowledge",
        "has_process_rule_or_role": True,
        "has_operational_problem_or_decision": True,
        "is_automated_or_bulk_template": False,
        "employee_substantively_engaged": True,
        "confidence": 0.9,
        "reason": "knowledge",
    }

    def _fake_flex(model: str, items: Any, *, on_result: Any, **kwargs: Any) -> dict:
        del model, kwargs
        out = {}
        for pos, it in enumerate(items):
            res = (
                BatchResult(
                    custom_id=it.custom_id,
                    status="error",
                    payload=None,
                    error='flex HTTP 429: {"error": {"code": "credit_balance_exhausted"}}',
                )
                if pos == 0
                else BatchResult(
                    custom_id=it.custom_id,
                    status="error",
                    payload=None,
                    error="flex 429",
                )
            )
            out[it.custom_id] = res
            on_result(res)
        return out

    sync_cids: list[str] = []

    def _fake_sync(
        cid: str, prompt: str, model: str, settings: Any, **kwargs: Any
    ) -> tuple[str, dict[str, Any]]:
        del prompt, model, settings, kwargs
        sync_cids.append(cid)
        return cid, payload

    monkeypatch.setattr(gate, "run_flex", _fake_flex)
    monkeypatch.setattr(gate, "_gate_sync_one", _fake_sync)
    monkeypatch.setattr(gate, "BATCH_MIN_THREADS", 1)
    monkeypatch.setenv("BRAIN_INTAKE_GATE_MODEL", "openai/gpt-6-luna")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("STRAITLY_API_KEY", "sk-straitly")
    monkeypatch.setattr("brain.seats.shared_model_routes", lambda _: {})
    get_settings.cache_clear()
    try:
        stats = gate.gate_pending_threads(db, get_settings())
    finally:
        get_settings.cache_clear()

    assert len(sync_cids) == 1
    assert stats["judged"] == 1
    assert stats["errors"] == 1
    rows = dict(
        db.execute("SELECT thread_key, verdict FROM cmap.intake_thread").fetchall()
    )
    db.commit()
    assert sorted(rows.values()) == ["kept", "pending"]


def test_reopen_and_reject_stale(
    db: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """B3: a late reply reopens a dropped thread; a stale verdict never publishes."""
    from brain.config import get_settings
    from brain.intake.reopen import reopen_on_change
    from brain.migrate import migrate

    migrate()
    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")

    def add(key: str, ext: str, body: str) -> None:
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, "
            "sent_at, body_text, raw, content_hash) VALUES ('email', %s, %s, "
            "'a@popcre.com', now(), %s, '{}'::jsonb, md5(%s))",
            (ext, key, body, body),
        )

    for key in ("late", "busy"):
        db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, title) "
            "VALUES ('email', %s, 'Subject')",
            (key,),
        )
        add(key, f"{key}-1", "Licensor approved the concept today.")
    with db.cursor() as cur:
        # A drop with no digest is judged again: nothing says what it saw.
        drop = "UPDATE cmap.intake_thread SET verdict = 'dropped' WHERE thread_key = 'late'"
        db.execute(drop)
        assert reopen_on_change(cur, "email", "late") is True
        assert reopen_on_change(cur, "email", "busy") is False
        db.execute(drop)
        # A reply prefix is not a new subject.
        db.execute(
            "UPDATE cmap.intake_thread SET title = 'RE: FW: Subject' WHERE thread_key = 'late'"
        )
        # Unchanged input leaves the decision alone.
        assert reopen_on_change(cur, "email", "late") is False
        # Late escalation on the dropped thread reopens it.
        add("late", "late-2", "Customer escalated: the shipment is two weeks late.")
        db.execute(
            "UPDATE cmap.intake_item SET sent_at = sent_at + interval '1 day' "
            "WHERE external_id = 'late-2'"
        )
        assert reopen_on_change(cur, "email", "late") is True
        # So does a change of title, sender or message order (#1529).
        for change in (
            "UPDATE cmap.intake_thread SET title = 'Shipment' WHERE thread_key = 'late'",
            "UPDATE cmap.intake_item SET author_ref = 'c@example.com' "
            "WHERE external_id = 'late-2'",
            "UPDATE cmap.intake_item SET sent_at = sent_at - interval '2 days' "
            "WHERE external_id = 'late-2'",
        ):
            db.execute(drop)
            db.execute(change)
            assert reopen_on_change(cur, "email", "late") is True, change
    db.commit()
    assert db.execute(
        "SELECT verdict FROM cmap.intake_thread WHERE thread_key = 'late'"
    ).fetchone() == ("pending",)
    db.commit()

    import json
    import threading

    import psycopg

    verdict = json.dumps(
        {
            "category": "knowledge",
            "has_process_rule_or_role": True,
            "has_operational_problem_or_decision": True,
            "is_automated_or_bulk_template": False,
            "employee_substantively_engaged": True,
            "confidence": 0.9,
            "reason": "knowledge",
        }
    )
    once = threading.Lock()
    landed: list[bool] = []

    def _fake_sync(cid: str, prompt: str, *args: Any, **kwargs: Any) -> Any:
        # A reply lands on 'busy' (from the collector's own connection) while
        # the classifier is still judging it.
        with once:
            if not landed:
                landed.append(True)
                with psycopg.connect(get_settings().database_url) as other:
                    other.execute(
                        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, "
                        "author_ref, sent_at, body_text, raw, content_hash) VALUES "
                        "('email', 'busy-2', 'busy', 'a@popcre.com', now(), "
                        "'Correction: the factory moved the date.', '{}'::jsonb, 'h2')"
                    )
                    with other.cursor() as cur:
                        reopen_on_change(cur, "email", "busy")
        return cid, gate.parse_gate_response(verdict)

    monkeypatch.setattr(gate, "_gate_sync_one", _fake_sync)
    monkeypatch.setenv("BRAIN_INTAKE_GATE_MODEL", "openai/gpt-5.2")
    monkeypatch.setenv("BRAIN_INTAKE_GATE_FLEX", "false")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    get_settings.cache_clear()
    try:
        stats = gate.gate_pending_threads(db, get_settings())
    finally:
        get_settings.cache_clear()

    rows = dict(
        db.execute("SELECT thread_key, verdict FROM cmap.intake_thread").fetchall()
    )
    db.commit()
    assert rows == {"late": "kept", "busy": "pending"}, (stats, caplog.text[-2000:])
    assert stats["stale"] == 1 and stats["judged"] == 1


@pytest.mark.parametrize("batch_ok", [True, False])
def test_gate_uses_batch_when_the_seat_has_no_flex_tier(
    db: Any, monkeypatch: pytest.MonkeyPatch, batch_ok: bool
) -> None:
    """#1081: a seat without flex was refused every hour and never sorted a thread."""
    from brain.config import get_settings
    from brain.llm_batch import FLEX_UNSUPPORTED_ERROR
    from brain.migrate import migrate

    migrate()
    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")
    db.execute("INSERT INTO cmap.intake_thread (origin, thread_key, title) VALUES ('email', 'nf', 'S')")
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, sent_at, "
        "body_text, raw, content_hash) VALUES ('email', 'nf-1', 'nf', 'a@popcre.com', now(), "
        "'Licensor approved the concept today.', '{}'::jsonb, 'h')"
    )
    db.commit()
    payload = {
        "category": "knowledge", "has_process_rule_or_role": True,
        "has_operational_problem_or_decision": True, "is_automated_or_bulk_template": False,
        "employee_substantively_engaged": True, "confidence": 0.9, "reason": "knowledge",
    }

    def no_flex(_model: str, items: Any, *, on_result: Any, **_kw: Any) -> None:
        for item in items:
            on_result(BatchResult(item.custom_id, "error", None, error=FLEX_UNSUPPORTED_ERROR))

    monkeypatch.setattr(gate, "run_flex", no_flex)
    def batch(_model: str, items: Any, **_kw: Any) -> dict[str, BatchResult]:
        if not batch_ok:
            raise gate.BatchError("batch create failed")
        return {i.custom_id: BatchResult(i.custom_id, "ok", payload) for i in items}

    def full_price(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("sorting never retries at full price")

    monkeypatch.setattr(gate, "submit_and_wait_batch", batch)
    monkeypatch.setattr(gate, "_gate_sync_one", full_price)
    monkeypatch.setenv("BRAIN_INTAKE_GATE_MODEL", "openai/gpt-5.2")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    get_settings.cache_clear()
    try:
        stats = gate.gate_pending_threads(db, get_settings())
    finally:
        get_settings.cache_clear()
    assert (stats["judged"], stats["errors"]) == (int(batch_ok), 0)
