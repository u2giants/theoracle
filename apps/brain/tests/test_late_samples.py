"""#2197: name the step that made a sample late only when dated words show it."""

from __future__ import annotations

import json
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from brain import late_samples as ls

DAYS = {
    ls.REVIEW: {"Marvel": 3.0},
    ls.RE_REVIEW: {"Marvel": 1.0},
    ls.SAMPLING: {"Plain Canvas": 6.0, "Framed MDF": 10.0},
}
SKU = "AAA62MVZZ01"


def d(day: int, month: int = 3) -> date:
    return date(2026, month, day)


def sample(photos: date, **over: Any) -> ls.Sample:
    fields = {
        "item_id": 1, "sku": SKU, "description": "Canvas", "licensor": "MARVEL",
        "submitted": d(1), "approved": d(3), "photos": photos,
        "revisions": [], "submissions": 1, **over,
    }
    fields.setdefault("reviews", [(fields["submitted"], fields["approved"])])
    return ls.Sample(**fields)


def read(files: date | None = None, **over: Any) -> ls.Reading:
    return ls.Reading(**{"product_type": "Plain Canvas", "files_sent": files, **over})


# ------------------------------------------------------- naming the step


def test_factory_over_its_days_is_named() -> None:
    verdict = ls.judge(sample(d(24)), read(d(4)), DAYS)
    assert (verdict.step, verdict.late_days) == ("factory", 13)
    assert verdict.spans["factory"] == {"actual": 20, "allowed": 6}


def test_files_sent_late_is_named_even_when_the_factory_was_fast() -> None:
    assert ls.judge(sample(d(28)), read(d(23)), DAYS).step == "files_sent"


def test_licensor_and_our_revision_are_named() -> None:
    slow = sample(d(24), approved=d(18))
    assert ls.judge(slow, read(d(18)), DAYS).step == "licensor_approval"
    ours = sample(d(24), approved=d(18), submissions=2,
                  reviews=[(d(1), d(3)), (d(17), d(18))], revisions=[(d(3), d(17))])
    assert ls.judge(ours, read(d(18)), DAYS).step == "our_revision"


def test_every_cause_the_owner_asked_about_can_be_named() -> None:
    """Owner ruling 2026-12-24 (docs/owner-rulings.md, #2197): Oracle must say whether the
    factory, the licensor or our own design files and changes held a sample up. Never answer
    a review finding by removing one of these causes; change the allowed days instead."""
    ours = sample(d(24), approved=d(18), submissions=2,
                  reviews=[(d(1), d(3)), (d(17), d(18))], revisions=[(d(3), d(17))])
    named = {
        ls.judge(sample(d(24)), read(d(4)), DAYS).step,
        ls.judge(sample(d(24), approved=d(18)), read(d(18)), DAYS).step,
        ls.judge(sample(d(28)), read(d(23)), DAYS).step,
        ls.judge(ours, read(d(18)), DAYS).step,
    }
    assert named == {"factory", "licensor_approval", "files_sent", "our_revision"}
    assert named <= set(ls.STEP_WORDS)  # and each can be told to a person


def test_files_within_the_agreed_days_are_shown_and_not_called_late() -> None:
    sent = d(3) + timedelta(days=ls.FILES_ALLOWED_DAYS)
    verdict = ls.judge(sample(d(24)), read(sent), DAYS)
    assert verdict.step == "factory"
    assert verdict.spans["files_sent"] == {"actual": 4, "allowed": 4}


def test_files_sent_at_once_leave_the_factory_no_spare_days() -> None:
    late = ls.judge(sample(d(13)), read(d(3)), DAYS)  # 10 days for a stage of 6
    assert (late.step, late.late_days) == ("factory", 3)
    # The same photos are on time when our files took the 4 days.
    assert ls.judge(sample(d(13)), read(d(7)), DAYS).step == "on_time"


def test_a_long_files_wait_with_no_order_blames_nobody() -> None:
    limit = d(3) + timedelta(days=ls.FILES_UNEXPLAINED_DAYS)

    def verdict(files: date, ordered: date | None = None) -> ls.Verdict:
        item = sample(files + timedelta(days=5), ordered=ordered)
        return ls.judge(item, read(files), DAYS)

    assert verdict(limit).step == "files_sent"  # up to the limit it is our own delay
    past = limit + timedelta(days=1)
    assert verdict(past).step == "cause_not_known"
    assert verdict(past).spans[ls.UNEXPLAINED_WAIT] == {"actual": 31, "allowed": 4}
    assert "files_sent" not in verdict(past).spans  # so it is in no pattern about our files
    assert verdict(past, past + timedelta(days=1)).step == "cause_not_known"  # not there yet
    # With the order in hand the delay is ours, however long it was.
    assert verdict(past, d(2)).step == "files_sent"
    # A longer known delay after the files went out is still named.
    slow = sample(past + timedelta(days=60))
    assert ls.judge(slow, read(past), DAYS).step == "factory"


def test_on_time_is_not_late() -> None:
    assert ls.judge(sample(d(10)), read(d(4)), DAYS).step == "on_time"


def test_waiting_for_an_order_is_not_lateness() -> None:
    waited = sample(d(8, 5), ordered=d(1, 5))
    assert ls.judge(waited, read(d(2, 5)), DAYS).step == "waiting_for_order"
    # An order placed after our files excuses nothing.
    after = sample(d(8, 4), ordered=d(6, 4))
    assert ls.judge(after, read(d(1, 4)), DAYS).step == "files_sent"
    # Without a files date nothing shows that the order held us up.
    assert ls.judge(waited, read(None), DAYS).step == "cause_not_known"


def test_files_sent_before_the_approval_start_the_factorys_time() -> None:
    beside = sample(d(24), approved=d(18))
    verdict = ls.judge(beside, read(d(2)), DAYS)
    assert verdict.step == "factory"
    assert verdict.spans["factory"] == {"actual": 22, "allowed": 6}
    assert verdict.spans["licensor_approval"]["actual"] == 1  # only until our files went out
    # The same slow approval is the cause when our files waited for it.
    assert ls.judge(beside, read(d(18)), DAYS).step == "licensor_approval"


def test_our_changes_after_the_files_are_not_the_factorys_days() -> None:
    changed = sample(d(24), approved=d(20), submissions=2,
                     reviews=[(d(1), d(4)), (d(19), d(20))], revisions=[(d(4), d(19))])
    verdict = ls.judge(changed, read(d(2)), DAYS)
    assert verdict.step == "our_revision"
    assert verdict.spans["factory"]["actual"] == 7


def test_photos_before_the_approval_never_blame_the_licensor() -> None:
    built = ls.build_sample(7, SKU, "Canvas", [
        ("Concept Submitted", d(1), "POP"), (ls.PHOTOS, d(24), ""),
        ("Concept Approved", d(30), "Marvel"),
    ])
    assert built is not None and (built.approved, built.licensor) == (d(30), "MARVEL")
    assert ls.judge(built, read(d(3)), DAYS).step == "factory"
    assert ls.judge(built, read(None), DAYS).step == "cause_not_known"


def test_cause_is_not_known_without_a_files_date() -> None:
    assert ls.judge(sample(d(24)), read(None), DAYS).step == "cause_not_known"


def test_time_no_step_covers_is_not_blamed_on_a_step() -> None:
    # 58 days to the approval, 2 of them review.
    reopened = sample(d(3, 5), approved=d(28, 4), reviews=[(d(1), d(3))])
    assert ls.judge(reopened, read(d(28, 4)), DAYS).step == "cause_not_known"


@pytest.mark.parametrize(
    ("change", "product_type"), [({"licensor": "NOBODY"}, "Plain Canvas"), ({}, None)]
)
def test_no_stage_days_means_no_verdict(change: dict[str, Any], product_type: str | None) -> None:
    verdict = ls.judge(sample(d(24), **change), read(d(4), product_type=product_type), DAYS)
    assert verdict.step == "not_judged"


# ----------------------------------------------- DesignFlow's own records


def test_build_sample_counts_review_and_revision_days() -> None:
    built = ls.build_sample(7, SKU, "Canvas", [
        (ls.PHOTOS, d(30), ""), ("Concept Submitted", d(1), "POP"),
        ("Concept Needs Revisions", d(4), "Marvel"), ("Concept Resubmitted", d(9), "POP"),
        ("Concept Approved", d(11), "Marvel"),
    ])
    assert built is not None
    assert built.reviews == [(d(1), d(4)), (d(9), d(11))]
    assert (built.revisions, built.submissions) == ([(d(4), d(9))], 2)
    assert (built.licensor, built.approved) == ("MARVEL", d(11))


def test_build_sample_needs_an_approval_and_photos() -> None:
    records = [("Concept Submitted", d(1), "POP"), (ls.PHOTOS, d(9), "")]
    assert ls.build_sample(7, SKU, "Canvas", records) is None
    assert ls.build_sample(7, SKU, "Canvas", records[:1]) is None


# -------------------------------------------------- what the mail may prove


def line(text: str, on: date) -> dict[str, Any]:
    return {"key": "p1", "source_id": "s1", "date": on, "title": "", "text": text}


def checked(passage: dict[str, Any], on: str, quote: str) -> date | None:
    reply = {"files_sent": {"date": on, "passage": "p1", "quote": quote}}
    return ls.check_reading(reply, [passage], sample(d(24)), set()).files_sent


def test_a_date_needs_words_that_are_in_the_mail() -> None:
    passage = line("3.4.2026 Kim: here are the files", d(4))
    assert checked(passage, "2026-03-04", "3.4.2026 Kim: here are  the files") == d(4)
    assert checked(passage, "2026-03-04", "here are the files") == d(4)
    assert checked(passage, "2026-03-04", "files were sent") is None  # not in the mail
    assert checked(passage, "2026-03-05", "3.4.2026 Kim: here are the files") is None
    assert checked(passage, "soon", "here are the files") is None


def test_a_short_date_takes_the_year_of_its_line() -> None:
    passage = line(f"3.9.2026 Kim: {SKU} was sent on 3/4", d(9))
    assert checked(passage, "2026-03-04", f"{SKU} was sent on 3/4") == d(4)
    assert checked(passage, "2025-03-04", f"{SKU} was sent on 3/4") is None


def test_files_from_before_the_submission_belong_to_another_round() -> None:
    passage = line("2.20.2026 Kim: here are the files", d(20, 2))
    assert checked(passage, "2026-02-20", "here are the files") is None


def test_a_line_about_other_items_proves_nothing_here() -> None:
    other = line("3.4.2026 Kim: files for BBB62MVZZ02", d(4))
    assert checked(other, "2026-03-04", "3.4.2026 Kim: files for") is None
    but_one = line("3.4.2026 Kim: all files, only BBB62MVZZ02 is still pending", d(4))
    assert checked(but_one, "2026-03-04", "3.4.2026 Kim: all files") == d(4)
    ours = line(f"3.4.2026 Kim: all files, only {SKU} is still pending", d(4))
    assert checked(ours, "2026-03-04", "3.4.2026 Kim: all files") is None
    both = line(f"3.4.2026 Kim: files for BBB62MVZZ02, {SKU}", d(4))
    assert checked(both, "2026-03-04", "3.4.2026 Kim: files for") == d(4)


def test_short_quote_cannot_hide_pending_item_in_full_mail() -> None:
    passage = line(f"Here are the files. Only {SKU} is still pending.", d(4))
    passage["title"] = "Artwork"
    assert checked(passage, "2026-03-04", "Here are the files") is None


def test_designflows_own_files_date_wins_over_the_mail() -> None:
    recorded = sample(d(24), files_sent=d(20))
    assert ls.judge(recorded, read(d(4)), DAYS).step == "files_sent"
    assert ls.judge(recorded, read(None), DAYS).step == "files_sent"


def test_a_sample_request_date_only_stands_in_when_mail_gives_no_files_date() -> None:
    asked = sample(d(24), requested=d(20))
    assert ls.judge(asked, read(None), DAYS).step == "files_sent"
    assert ls.judge(asked, read(d(4)), DAYS).step == "factory"  # the mailed day wins


@pytest.mark.parametrize(
    ("sent", "typed", "kept", "asked"),
    [
        ("2026-03-25", [], None, None), ("2026-02-28", [], None, None),
        ("2026-03-04", [], d(4), None), ("2026-03-04", ["3/5/2026"], d(4), d(5)),
        (None, ["3/5/2026"], None, d(5)), ("2026-03-25", ["3.5.26"], None, d(5)),
        # An impossible request date is refused.
        (None, ["3/5/1930"], None, None), (None, ["Maple"], None, None),
        (None, ["2/28/2026"], None, None),
        (None, ["3/5/2026", "3/9/2026", "3/30/2026"], None, d(9)),
    ],
)
def test_a_recorded_files_date_from_another_round_is_ignored(
    monkeypatch: pytest.MonkeyPatch, sent: str | None, typed: list[str], kept: date | None,
    asked: date | None,
) -> None:
    rows = {
        ls.STAGE_DAYS_SQL: [(*stage, scope, n) for stage, by in DAYS.items()
                            for scope, n in by.items()],
        ls.RECORDS_SQL: [(1, "Concept Submitted", "2026-03-01", "POP"),
                         (1, "Concept Approved", "2026-03-03", "Marvel"),
                         (1, ls.PHOTOS, "2026-03-24", "")],
        ls.ITEMS_SQL: [(1, SKU, "Canvas", "Wall", sent)],
        ls.REQUESTS_SQL: [(SKU, text) for text in typed],
    }

    class Source:
        read_only = False

        def __enter__(self) -> Source:
            return self

        def __exit__(self, *_: object) -> None: ...

        def execute(self, sql: str, _: Any = None) -> Any:
            return SimpleNamespace(fetchall=lambda: rows.get(sql, []))

    monkeypatch.setattr(ls.psycopg, "connect", lambda *_, **__: Source())
    settings: Any = SimpleNamespace(order_history_database_url="db")
    ((item,), _) = ls.read_designflow(settings, d(1))
    assert (item.files_sent, item.requested, item.merch) == (kept, asked, "Wall")
    if kept or asked:
        return
    assert ls.judge(item, read(None), DAYS).step == "cause_not_known"
    assert ls.judge(item, read(d(4)), DAYS).step == "factory"


def test_unlisted_product_type_and_reason_are_dropped() -> None:
    passage = line("3.4.2026 Kim: Acme says the printer is busy", d(4))
    reply = {
        "product_type": "Spaceship",
        "reason": {"kind": "bad_luck", "passage": "p1", "quote": "printer is busy"},
    }
    got = ls.check_reading(reply, [passage], sample(d(24)), set(DAYS[ls.SAMPLING]))
    assert (got.product_type, got.reason) == (None, "not_stated")
    reply["product_type"] = "Plain Canvas"
    reply["reason"]["kind"] = "factory_busy"
    got = ls.check_reading(reply, [passage], sample(d(24)), set(DAYS[ls.SAMPLING]))
    assert (got.product_type, got.reason) == ("Plain Canvas", "factory_busy")


# --------------------------------------------------- the daily run, stored


def mail(db: Any, title: str, text: str, on: str, scope: str = "workspace") -> str:
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, effective_date, "
        "read_state, origin, visibility_scope) VALUES ('text', %s, 'k', gen_random_uuid()::text, "
        "10, %s, 'read', 'email', %s) RETURNING id::text",
        (title, on, scope),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, %s, 5)",
        (source_id, text),
    )
    db.commit()
    return source_id


@pytest.fixture()
def model(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """DesignFlow and the model, faked; returns the prompts sent."""
    prompts: list[str] = []
    today = date.today()
    item = sample(
        today - timedelta(days=5), submitted=today - timedelta(days=30),
        approved=today - timedelta(days=28),
    )

    def post(messages: list[dict[str, Any]], settings: Any) -> dict[str, Any]:
        prompts.append(messages[0]["content"])
        on = today - timedelta(days=27)
        reply = {
            "product_type": "Plain Canvas",
            "files_sent": {"date": on.isoformat(), "passage": "p1", "quote": "here are the files"},
            "reason": None,
        }
        return {"choices": [{"message": {"content": json.dumps(reply)}}]}

    monkeypatch.setattr(ls, "read_designflow", lambda settings, since: ([item], DAYS))
    monkeypatch.setattr(ls, "stage_model", lambda settings, stage: "fake")
    monkeypatch.setattr(ls, "_post_chat", post)
    return prompts


def test_refresh_reads_once_and_stores_the_step(db: Any, model: list[str]) -> None:
    on = date.today() - timedelta(days=27)
    text = f"{SKU}\n{on.month}.{on.day}.{on.year} Kim: here are the files\nthanks"
    mail(db, "D1234 Canvas", text, on.isoformat())
    mail(db, "RE: D1234 Canvas", text, on.isoformat())  # a reply repeats the list
    mail(db, "D1234 kept back", f"{text} hidden", on.isoformat(), "quarantined")
    stats = ls.refresh_late_samples()
    assert (stats["read"], stats["factory"]) == (1, 1)
    assert model[0].count("here are the files") == 1
    assert "hidden" not in model[0]
    step, sources = db.execute(
        "SELECT step, source_ids::text[] FROM cmap.sample_delay"
    ).fetchone()
    assert (step, len(sources)) == ("factory", 1)
    db.rollback()
    # Same mail: judged again, never paid for again.
    assert ls.refresh_late_samples()["read"] == 0
    assert len(model) == 1


def test_refresh_without_mail_says_not_known(db: Any, model: list[str]) -> None:
    ls.refresh_late_samples()
    assert db.execute("SELECT step FROM cmap.sample_delay").fetchone()[0] == "cause_not_known"


# ------------------------------------------------------------- the pattern


@pytest.mark.parametrize("step", ["files_sent", "our_revision"])
def test_our_own_slow_steps_are_told_to_get_shorter(step: str) -> None:
    spans = [{"actual": n, "allowed": 4} for n in (6, 7, 9)]
    told = ls._suggestion(step, "all", "all samples", spans)
    assert told == "Shorten this step: it usually takes 7 days, against 4."


def store(db: Any, n: int, factory_days: int, batch: int | None = None) -> None:
    approved = d(1) + timedelta(days=n if batch is None else batch)
    item = sample(
        approved + timedelta(days=1 + factory_days), item_id=n,
        submitted=approved - timedelta(days=2), approved=approved, factory="Acme",
    )
    reading = read(approved + timedelta(days=1), reason="factory_busy")
    ls._save(db, item, reading, ls.judge(item, reading, DAYS), "h")


def test_pattern_needs_five_batches_and_suggests_a_stage_time(db: Any) -> None:
    for n, days in enumerate((12, 13, 14, 15)):
        store(db, n, days)
    store(db, 90, 15, batch=3)  # the same job as the fourth, not a fifth
    assert ls.load_patterns(db, d(1, 6)) == []
    store(db, 4, 20)
    found = {(p["step"], p["by"]): p for p in ls.load_patterns(db, d(1, 6))}
    by_type = found[("factory", "product_type")]
    assert (by_type["batches"], by_type["over"], by_type["main_cause"]) == (5, 5, 5)
    assert by_type["days_over"] == 8
    assert by_type["reason"] == "the factory was busy"
    assert by_type["suggestion"] == "Plan 15 days for this stage for Plain Canvas, not 6."
    assert found[("factory", "factory")]["name"] == "Acme"
    assert ("files_sent", "all") not in found  # that step kept its time


def test_a_step_that_keeps_its_time_is_no_pattern(db: Any) -> None:
    for n in range(6):
        store(db, n, 6)
    assert ls.load_patterns(db, d(1, 6)) == []
    store(db, 6, 30)  # one slow batch is reported, but changes no stage time
    (pattern, *_) = [p for p in ls.load_patterns(db, d(1, 6)) if p["by"] == "product_type"]
    assert (pattern["over"], pattern["suggestion"]) == (1, "")


def test_record_gap_counts_what_the_missing_date_hid(db: Any) -> None:
    def add(n: int, reading: ls.Reading, **over: Any) -> None:
        item = sample(d(24), item_id=n, approved=d(3) + timedelta(days=n), **over)
        ls._save(db, item, reading, ls.judge(item, reading, DAYS), "h")

    assert ls.load_record_gap(db, d(1, 6)) == {
        "late": 0, "not_recorded": 0, "cause_hidden": 0, "waited_no_order": 0,
    }
    add(1, read(None))  # no date anywhere
    add(2, read(d(6)))  # only mail had it
    add(3, read(None), files_sent=d(7))  # DesignFlow had it
    assert ls.load_record_gap(db, d(1, 6)) == {
        "late": 3, "not_recorded": 2, "cause_hidden": 1, "waited_no_order": 0,
    }
    long = sample(d(20, 5), item_id=4)
    reading = read(d(15, 5))  # a long wait for our files and no order
    ls._save(db, long, reading, ls.judge(long, reading, DAYS), "h")
    assert ls.load_record_gap(db, d(1, 6)) == {
        "late": 4, "not_recorded": 3, "cause_hidden": 1, "waited_no_order": 1,
    }


def test_daily_review_reaches_the_admin_feed(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import MagicMock

    from brain import consultant
    from brain.api import proactive

    assert dict(consultant.STEPS)["late_samples"] is ls.refresh_late_samples
    pool = MagicMock()
    conn = pool.connection.return_value.__enter__.return_value
    monkeypatch.setattr(proactive, "get_pool", lambda: pool)
    monkeypatch.setattr(proactive, "get_settings", MagicMock())
    monkeypatch.setattr(proactive, "feed", lambda conn, limit: [])
    conn.execute.return_value.fetchone.return_value = (5, 0, 0, 2)
    conn.execute.return_value.fetchall.side_effect = [
        [("factory", 5, d(25))],
        [("MARVEL", d(n), d(24), "Plain Canvas", "Acme", "factory", "factory_busy",
          {"factory": {"actual": 12, "allowed": 6}}) for n in range(1, 6)],
        [],
    ]
    report, = proactive.list_runs(MagicMock(), limit=10)["runs"]
    assert "5 late batches" in report["summary_md"]
    assert "5 of 5 batches" in report["summary_md"]
    assert "Plan 12 days" in report["summary_md"]
    line, = [x for x in report["summary_md"].splitlines() if "no order found" in x]
    assert "more than 30 days after approval, no order found by then (2 batches)" in line
    assert "our assumption" in line


# ------------------------------------------------------- the chat answer

ADMIN = "00000000-0000-4000-8000-0000000000a1"
EMPLOYEE = "00000000-0000-4000-8000-0000000000b1"
WHY = "Why do our samples come late?"


@pytest.mark.parametrize(("audience", "employee", "admin"), [
    ("everyone", "names", "names"), ("totals", "totals", "names"), ("admins", "", "names"),
])
def test_chat_tells_each_reader_what_the_setting_allows(
    db: Any, monkeypatch: pytest.MonkeyPatch, audience: str, employee: str, admin: str
) -> None:
    from brain.answer import calc
    from brain.answer.numbers import late_sample_items

    assert ls.CHAT_AUDIENCE == "everyone"  # owner ruling 2026-12-30, Q169 A
    monkeypatch.setattr(ls, "CHAT_AUDIENCE", audience)
    monkeypatch.setattr(ls, "WINDOW_DAYS", 36500)
    for n in range(5):
        store(db, n, 20)
    db.commit()
    for reader, level in ((EMPLOYEE, employee), (ADMIN, admin)):
        calc.reset()
        text = "\n".join(late_sample_items(WHY, reader)[0])
        assert ("5 of 5 sample batches judged in the past year were late" in text) == bool(level)
        for name in ("Acme", "MARVEL", "Plain Canvas"):
            assert (name in text) == (level == "names"), (reader, name)
    # Nobody without an active employee account gets them, whatever the setting.
    assert late_sample_items(WHY, None) == ([], [])
    db.execute("UPDATE public.employees SET disabled_at = now() WHERE id = %s", (EMPLOYEE,))
    db.commit()
    try:
        assert late_sample_items(WHY, EMPLOYEE) == ([], [])
    finally:
        db.execute("UPDATE public.employees SET disabled_at = NULL WHERE id = %s", (EMPLOYEE,))
        db.commit()


def test_chat_counts_are_checked_again_and_only_for_late_samples(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import MagicMock

    from brain.answer import answer, calc, numbers

    rows = [
        ("MARVEL", d(n), d(24), "Plain Canvas", "Acme Co. Ltd.", "factory", "factory_busy",
         {"factory": {"actual": 12, "allowed": 6}}) for n in range(1, 6)
    ] + [("SEGA", d(1), d(9), None, None, "on_time", "not_stated", {}),
         ("SEGA", d(2), d(9), None, None, "cause_not_known", "not_stated", {})]
    monkeypatch.setattr(numbers, "get_pool", MagicMock())
    monkeypatch.setattr(ls, "_batches", lambda conn, today: rows)
    monkeypatch.setattr(answer, "clickup_duration_items", lambda question: ([], []))
    monkeypatch.setattr(answer, "stored_number_items", lambda question: ([], []))
    calc.reset()
    token = answer._EMPLOYEE_ID.set(ADMIN)
    try:
        lines, evidence = answer._measured_items(f"{WHY} Is it Plain Canvas?")
        assert answer._measured_items("How long does a sample ship?") == ([], [])
    finally:
        answer._EMPLOYEE_ID.reset(token)
    assert evidence == [None] * len(lines)
    # The staff rule is stated with both its conditions, and as judging nothing.
    assert "a factory is already chosen and no RFQ line has to be made" in lines[-1]
    assert "no batch is called late on that rule" in lines[-1]
    claims = [line.split(": ", 1)[1] for line in lines[:-1]]
    said = [calc.CALC_MARKER.sub("", claim).replace(" .", ".") for claim in claims]
    assert said[:3] == [
        "6 of 7 sample batches judged in the past year were late.",
        "Of the 6 late sample batches, the main cause was the factory in 5, and is not known in 1.",
        "For Plain Canvas, 5 of 5 sample batches with known dates for this step took "
        "longer than planned for making the sample "
        "at the factory, by a median of 6 days "
        "(suggestion: plan 12 days for this stage for Plain Canvas, not 6).",
    ]
    known = list(calc.registered().values())
    for claim, number in zip(claims, known, strict=True):
        assert len(answer._support_slices(claim)) == 1  # one sentence, so checked whole
        assert calc.check_computed_claim(claim, number, lambda ids: ids) is None
    # Any changed number or word is refused, and only that sentence is lost.
    for old, new in (("in 5", "in 4"), ("in 1", "in 2"), ("6 late", "7 late"),
                     ("the factory", "the Licensor's approval")):
        assert old in claims[1]
        ok, failed = answer._check_calculations([(claims[1].replace(old, new), ""), (claims[0], "")], {})
        assert (ok, failed) == ({1}, {0})
    other = claims[0].replace("of 7", "of 8")
    assert calc.check_computed_claim(other, known[0], lambda ids: ids) is not None
    rows.pop()  # judged again after the answer was drafted
    assert calc.check_computed_claim(claims[0], known[0], lambda ids: ids) is not None


def test_factories_rank_ahead_of_four_other_patterns() -> None:
    from unittest.mock import patch

    from brain.answer import numbers

    counts = dict(step_words="making the sample", over=5, batches=6, days_over=2, suggestion="")
    patterns = [dict(counts, by="licensor", name=name) for name in ("Apex", "Elm", "Oak", "Pine")]
    patterns.append(dict(counts, by="factory", name="Acme"))
    with (
        patch.object(numbers, "get_pool"),
        patch.object(ls, "load_batch_causes", return_value={"factory": 20}),
        patch.object(ls, "load_patterns", return_value=patterns),
    ):
        claims = numbers._late_claims("Which factories are slow at sampling?", ADMIN)
    assert len(claims[2:]) == 4
    assert claims[2].said.startswith("For Acme, ")


def test_the_causes_are_named_with_their_counts_and_not_known_last() -> None:
    from brain.answer.numbers import _causes_sentence

    late = {"cause_not_known": 32, "our_revision": 18, "files_sent": 43, "factory": 131,
            "licensor_approval": 30}
    assert _causes_sentence(late, 254) == (
        "Of the 254 late sample batches, the main cause was the factory in 131, our design files "
        "in 43, the Licensor's approval in 30 and our own changes in 18, and is not known in 32"
    )
    assert _causes_sentence({"factory": 1}, 1) == (
        "Of the 1 late sample batch, the main cause was the factory in 1")
    assert _causes_sentence({"cause_not_known": 2}, 2) == (
        "Of the 2 late sample batches, the main cause is not known in 2")


@pytest.mark.parametrize(("question", "asks"), [
    ("What delays our samples?", True), ("Which factory is slow at sampling?", True),
    ("为什么样品总是晚？", True), ("Who approves samples?", False),
    ("Why are orders late?", False),
])
def test_only_a_late_sample_question_gets_the_counts(question: str, asks: bool) -> None:
    from brain.answer.numbers import _ASKS_LATE_SAMPLES

    assert bool(_ASKS_LATE_SAMPLES.search(question)) is asks
