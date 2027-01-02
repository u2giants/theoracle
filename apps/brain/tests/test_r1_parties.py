import json

from brain.resolve import parties
from brain.resolve.parties import PartyFacts, item_parties


def _addr(a: str, n: str = "") -> dict:
    return {"emailAddress": {"address": a, "name": n}}


def test_email_sender_and_all_recipients():
    raw = {"from": _addr("Buyer@Retail.com", "B"), "toRecipients": [_addr("sales@popcre.com")],
           "ccRecipients": [_addr("ops@coldlion.com"), _addr("buyer@retail.com")]}
    (s, name), recips = item_parties("email", raw)
    assert s == "email:buyer@retail.com" and name == "B"
    assert [r[0] for r in recips] == ["email:sales@popcre.com", "email:ops@coldlion.com"]


def test_teams_mentions_and_clickup_assignees():
    raw = {"from": {"user": {"id": "u1", "displayName": "A"}},
           "mentions": [{"mentioned": {"user": {"id": "u2", "displayName": "M"}}}]}
    (s, _), r = item_parties("teams_chat", raw)
    assert s == "teams:u1" and r == [("teams:u2", "M")]
    raw = {"creator": {"id": 1, "email": "a@popcre.com", "username": "A"},
           "assignees": [{"id": 2, "username": "B"}]}
    (s, _), r = item_parties("clickup", raw)
    assert s == "email:a@popcre.com" and r == [("clickup:2", "B")]


def test_one_ask_item_has_one_asker_unless_forwarded():
    from brain.resolve.exchanges import asker_for

    ids = [("i1", "email:sender@ningbo.cn", False), ("i2", "email:fwd@popcre.com", True)]
    assert asker_for(ids, 1, "email:licensing@popcre.com") == "email:sender@ningbo.cn"
    assert asker_for(ids, 2, "email:orig@factory.cn") == "email:orig@factory.cn"


def test_stage_timing_p90_and_days():
    from datetime import datetime, timedelta

    from brain.resolve.understanding import _days, _p90

    t = datetime(2026, 12, 1)
    assert _days(t, t + timedelta(days=3)) == 3.0
    assert _days(None, t) is None
    assert _p90([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]) == 9


def test_correction_rejects_unknown_field():
    import pytest

    from brain.resolve.understanding import record_correction

    with pytest.raises(ValueError):
        record_correction(object(), kind="party", key="email:x@y.com", field="email", new_value="z")


def test_plan_groups_measure_lateness_only_from_recorded_actuals():
    import datetime as dt

    from brain.resolve.understanding import MIN_GROUP, plan_groups

    a, today = dt.date(2026, 11, 1), dt.date(2026, 12, 17)
    done = [("T", "PPS Approval", a, a + dt.timedelta(days=10), a + dt.timedelta(days=20), f"S{i}") for i in range(MIN_GROUP)]
    open_ = [("T", "PPS Approval", a, a + dt.timedelta(days=10), None, f"O{i}") for i in range(2)]
    thin = [("T", "Shipping", a, a + dt.timedelta(days=30), None, "X")]
    groups = plan_groups(done + open_ + thin, today)
    assert [g["stage"] for g in groups] == ["PPS Approval"]
    g = groups[0]
    assert g["basis"] == "designflow_plan" and g["pending"] == 2
    assert g["planned_days_median"] == 10 and g["actual_days_median"] == 20 and g["late_share"] == 1.0


def _facts(key: str, name: str, email: str | None = None) -> PartyFacts:
    fact = PartyFacts(key, email=email)
    fact.names[name] = 1
    fact.sent = 1
    return fact


def test_email_key_strips_trailing_dots_and_rejects_empty_domain() -> None:
    assert parties.email_key(" Buyer@Retail.Example... ") == "email:buyer@retail.example"
    assert parties.email_key("name@") is None


def test_name_normalization_handles_diacritics_last_first_and_suffix() -> None:
    assert parties._norm_person_name("Buyer, Érica (POP) - nd") == "erica buyer"
    assert parties._norm_person_name("Érica Núñez") == parties._norm_person_name("Erica Nunez")


def test_merge_identities_links_staff_aliases_external_guests_and_automation() -> None:
    emp = ("emp-1", "erica@popcre.com", "Erica Nunez", "Designer", "Design", False)
    facts = {
        "email:erica@popcre.com": _facts("email:erica@popcre.com", "Érica Núñez", "erica@popcre.com"),
        "email:erica@edgeho.me": _facts("email:erica@edgeho.me", "Erica Nunez", "erica@edgeho.me"),
        "teams:erica": _facts("teams:erica", "Erica Nunez"),
        "email:erica.nunez@gmail.com": _facts("email:erica.nunez@gmail.com", "Erica Nunez", "erica.nunez@gmail.com"),
        "email:licensing@popcre.com": _facts("email:licensing@popcre.com", "Licensing", "licensing@popcre.com"),
        "email:licensing@edgeho.me": _facts("email:licensing@edgeho.me", "Licensing", "licensing@edgeho.me"),
        "email:licensing@pop-creations.com": _facts("email:licensing@pop-creations.com", "Licensing", "licensing@pop-creations.com"),
        "teams:carol": _facts("teams:carol", "Buyer, Carol"),
        "email:carol.buyer@retail.example": _facts("email:carol.buyer@retail.example", "Carol Buyer", "carol.buyer@retail.example"),
        "email:carol.buyer.-nd@retail.example": _facts("email:carol.buyer.-nd@retail.example", "Carol Buyer", "carol.buyer.-nd@retail.example"),
        "email:bob+popdamqa1@popcre.com": _facts("email:bob+popdamqa1@popcre.com", "QA", "bob+popdamqa1@popcre.com"),
        "teams:bot": _facts("teams:bot", "Fireflies.ai Notetaker"),
    }
    by_email = {"erica@popcre.com": emp, "erica@edgeho.me": emp}
    by_local = {"erica": emp}
    by_email["erica.nunez@gmail.com"] = emp
    merged, aliases, emp_by_canonical = parties.merge_identities(
        facts, by_email, by_local, set(parties.POP_DOMAINS),
    )
    assert "teams:erica" in merged and "teams:erica" not in emp_by_canonical
    assert len({"email:erica@popcre.com", "email:erica@edgeho.me", "email:erica.nunez@gmail.com"} & set(merged)) == 1
    assert emp_by_canonical["email:erica@popcre.com"] == emp
    assert aliases["email:erica@edgeho.me"][1] == "same_employee"
    assert len({"email:licensing@popcre.com", "email:licensing@edgeho.me", "email:licensing@pop-creations.com"} & set(merged)) == 1
    assert aliases["teams:carol"][0] == "email:carol.buyer@retail.example"
    assert aliases["email:carol.buyer.-nd@retail.example"][0] == "email:carol.buyer@retail.example"
    assert "email:bob+popdamqa1@popcre.com" in merged
    assert "teams:bot" in merged


def test_merge_identities_does_not_link_first_name_or_generic_company_name() -> None:
    emp = ("emp-2", "emma@popcre.com", "Emma Employee", "", "", False)
    facts = {
        "email:emma@retail.example": _facts("email:emma@retail.example", "emma", "emma@retail.example"),
        "email:one@acme.example": _facts("email:one@acme.example", "ACME Solutions", "one@acme.example"),
        "email:two@acme.example": _facts("email:two@acme.example", "ACME Solutions", "two@acme.example"),
    }
    merged, aliases, _ = parties.merge_identities(
        facts, {emp[1]: emp}, {}, set(parties.POP_DOMAINS),
    )
    assert len(merged) == 3
    assert aliases == {}


def test_keep_sample_prefers_mentions_and_substantive_text() -> None:
    samples = [{"subject": "Brief", "text": "short", "from": ""}]
    assert parties._keep_sample(
        samples,
        {"subject": "Thread", "text": "Hi Carol, the shipment arrived at the warehouse today.", "from": ""},
        1,
        {"carol"},
    )
    assert samples[0]["subject"] == "Thread"
    assert not parties._keep_sample(
        samples,
        {"subject": "Thread", "text": "Hi Carol, the shipment arrived at the warehouse today.", "from": ""},
        1,
        {"carol"},
    )


def test_profile_input_includes_domain_colleagues_and_party_context(db) -> None:
    db.execute("DELETE FROM cmap.party WHERE identity_key LIKE 'email:%@retail.example'")
    db.execute(
        "INSERT INTO cmap.party (identity_key, email, display_name, side, role, role_basis, confidence, organization, org_kind, messages_sent, messages_received) "
        "VALUES ('email:peer@retail.example','peer@retail.example','Retail Peer','external','Retail buyer','evidence',0.8,'Retail Co','customer',12,9)"
    )
    db.commit()
    profile = {
        "aliases": ["teams:carol"], "directory_disabled": True, "shared_mailbox_hint": True,
        "sends_to": [], "hears_from": [], "sent_samples": [], "received_samples": [],
    }
    prompt = parties._profile_input(db, [("email:carol@retail.example", "Carol", profile, 0, 3, "external", None)])
    assert '"same_domain_known"' in prompt and "Retail buyer" in prompt
    assert '"aliases": ["teams:carol"]' in prompt
    assert '"directory_disabled": true' in prompt
    assert '"shared_mailbox_hint": true' in prompt


def test_party_sync_disabled_and_interval_gating(db, monkeypatch) -> None:
    from brain.config import Settings

    db.execute("DELETE FROM cmap.job WHERE kind = 'party_sync'")
    db.commit()
    disabled = Settings(brain_party_sync_enabled=False)
    assert parties.run_party_sync(disabled) == {"enabled": False}
    assert not parties.maybe_queue_party_sync(disabled)
    enabled = Settings(brain_party_sync_enabled=True)
    assert parties.maybe_queue_party_sync(enabled)
    assert not parties.maybe_queue_party_sync(enabled)
    # Six hours from the last finished run, so a restart does not start one (#3222).
    db.execute("UPDATE cmap.job SET state='done', finished_at=now()-interval '5 hours' WHERE kind='party_sync'")
    db.commit()
    assert not parties.maybe_queue_party_sync(enabled)
    db.execute("UPDATE cmap.job SET finished_at=now()-interval '21601 seconds' WHERE kind='party_sync'")
    db.commit()
    assert parties.maybe_queue_party_sync(enabled)
    db.execute("DELETE FROM cmap.job WHERE kind = 'party_sync'")
    db.commit()


def test_party_sync_runs_collect_then_bounded_profile(db, monkeypatch) -> None:
    from brain.config import Settings

    calls = []
    monkeypatch.setattr(parties, "collect_parties", lambda conn: calls.append("collect") or {"total": 0})
    monkeypatch.setattr(parties, "profile_parties", lambda conn, **kwargs: calls.append(("profile", kwargs)) or {"profiled": 0})

    class _Pool:
        def connection(self):
            from contextlib import nullcontext
            return nullcontext(db)

    monkeypatch.setattr("brain.db.get_pool", lambda cfg: _Pool())
    out = parties.run_party_sync(Settings(brain_party_sync_enabled=True, brain_party_profile_batch_limit=17))
    assert out == {"enabled": True, "collected": {"total": 0}, "profiled": {"profiled": 0}}
    assert calls == ["collect", ("profile", {"limit": 17, "only_unprofiled": True, "workers": 4})]


def test_collect_parties_merges_aliases_and_preserves_corrected_state(db, monkeypatch) -> None:
    from brain.resolve.understanding import record_correction

    ids = ["r1fu-staff", "r1fu-guest", "r1fu-mail", "r1fu-teams", "r1fu-generic", "r1fu-emma"]
    db.execute("DELETE FROM cmap.intake_item WHERE external_id = ANY(%s)", (ids,))
    db.execute("DELETE FROM cmap.party_alias WHERE identity_key LIKE 'email:%@r1followup.example' OR identity_key LIKE 'teams:r1fu%%' OR identity_key IN ('email:carol.alias@retail.example')")
    db.execute("DELETE FROM cmap.party WHERE identity_key LIKE 'email:%@r1followup.example' OR identity_key LIKE 'teams:r1fu%%' OR identity_key IN ('email:carol@retail.example')")
    db.execute("DELETE FROM public.employees WHERE email LIKE '%@r1followup.example' OR email IN ('erica@popcre.com','erica@edgeho.me','emma@popcre.com')")
    active_id = db.execute(
        "INSERT INTO public.employees (id,email,name,role,department,disabled_at) VALUES (gen_random_uuid(),'erica@popcre.com','Erica Nunez','Designer','Design',NULL) RETURNING id"
    ).fetchone()[0]
    disabled_id = db.execute(
        "INSERT INTO public.employees (id,email,name,role,department,disabled_at) VALUES (gen_random_uuid(),'erica@edgeho.me','Erica Nunez','','',now()) RETURNING id"
    ).fetchone()[0]
    assert active_id != disabled_id
    db.execute("INSERT INTO public.employees (id,email,name,role) VALUES (gen_random_uuid(),'emma@popcre.com','Emma Employee','Designer')")

    def insert(external_id, sender, name, origin="email", recipients=None):
        raw = {"from": _addr(sender, name), "toRecipients": [_addr(*r) for r in recipients or []], "ccRecipients": [], "subject": "Sample"}
        db.execute(
            "INSERT INTO cmap.intake_item (origin,external_id,thread_key,sent_at,body_text,raw) VALUES (%s,%s,'r1-followup-thread',now(),%s,%s::jsonb)",
            (origin, external_id, "Evidence about " + name + " and the delivery." * 30, json.dumps(raw)),
        )

    insert(ids[0], "erica@popcre.com", "Érica Núñez", recipients=[("erica@edgeho.me", "Erica Nunez")])
    insert(ids[1], "carol@retail.example", "Carol Buyer")
    raw = {"from": {"user": {"id": "r1fu-carol", "displayName": "Buyer, Carol"}}, "mentions": []}
    db.execute("INSERT INTO cmap.intake_item (origin,external_id,thread_key,sent_at,body_text,raw) VALUES ('teams_chat',%s,'r1-followup-thread',now(),'Carol buyer evidence',%s::jsonb)", (ids[3], json.dumps(raw)))
    insert(ids[2], "one@r1followup.example", "ACME Solutions")
    insert(ids[4], "two@r1followup.example", "ACME Solutions")
    insert(ids[5], "emma@retail.example", "Emma")
    db.execute("INSERT INTO cmap.party (identity_key,display_name,email,side,role,role_basis,confidence,organization,profiled_at) VALUES ('email:one@r1followup.example','ACME Solutions','one@r1followup.example','internal','POP employee','evidence',0.8,'POP Creations',now())")
    db.execute("INSERT INTO cmap.party (identity_key,display_name,email,side,role,role_basis,confidence,organization,profiled_at) VALUES ('email:carol@retail.example','Carol Buyer','carol@retail.example','external','Buyer','corrected',1,'Retail Co',now()) ON CONFLICT (identity_key) DO UPDATE SET role='Buyer',role_basis='corrected',confidence=1,organization='Retail Co',profiled_at=now()")
    db.commit()

    stats = parties.collect_parties(db)
    db.commit()
    staff = db.execute("SELECT identity_key,employee_id FROM cmap.party WHERE identity_key LIKE 'email:erica%@%'").fetchall()
    assert len(staff) == 1 and str(staff[0][1]) == str(active_id)
    assert db.execute("SELECT canonical_key FROM cmap.party_alias WHERE identity_key='email:erica@edgeho.me'").fetchone()[0] == staff[0][0]
    assert db.execute("SELECT side FROM cmap.party WHERE identity_key='email:carol@retail.example'").fetchone()[0] == "external"
    assert db.execute("SELECT role_basis FROM cmap.party WHERE identity_key='email:carol@retail.example'").fetchone()[0] == "corrected"
    assert db.execute("SELECT side,profiled_at FROM cmap.party WHERE identity_key='email:one@r1followup.example'").fetchone() == ("external", None)
    assert db.execute("SELECT count(*) FROM cmap.party WHERE identity_key IN ('email:one@r1followup.example','email:two@r1followup.example')").fetchone()[0] == 2
    assert db.execute("SELECT side,person_entity_id FROM cmap.party WHERE identity_key='email:emma@retail.example'").fetchone() == ("external", None)
    assert stats["merged_aliases"] >= 2
    assert db.execute("SELECT count(*) FROM cmap.party WHERE identity_key IN ('teams:r1fu-carol','email:erica@edgeho.me')").fetchone()[0] == 0

    rendered = parties.describe(db, ["teams:r1fu-carol", "email:carol@retail.example"])
    assert rendered["teams:r1fu-carol"] == rendered["email:carol@retail.example"]
    db.execute(
        "INSERT INTO cmap.party_alias (identity_key,canonical_key,match_reason) VALUES ('email:carol.alias@retail.example','email:carol@retail.example','test')"
    )
    raw = {"from": _addr("carol@retail.example", "Carol Buyer"), "toRecipients": [_addr("carol.alias@retail.example", "Carol Buyer")], "ccRecipients": []}
    db.execute("INSERT INTO cmap.intake_item (origin,external_id,thread_key,sent_at,body_text,raw) VALUES ('email','r1fu-context','r1-followup-thread',now(),'Duplicate identity context',%s::jsonb)", (json.dumps(raw),))
    db.commit()
    assert parties.people_context(db, "email", "r1-followup-thread").count("Carol Buyer") == 1

    from brain.resolve import understanding

    monkeypatch.setattr(understanding, "call_json", lambda *args, **kwargs: ({"reason": "External retailer evidence", "rule": "", "similar": {}}, "test"))
    result = record_correction(db, kind="party", key="teams:r1fu-carol", field="role", new_value="Retail buyer", reason="confirmed")
    assert result["reason"] == "confirmed"
    assert db.execute("SELECT role,role_basis FROM cmap.party WHERE identity_key='email:carol@retail.example'").fetchone() == ("Retail buyer", "corrected")


def test_directory_uses_verified_addresses_and_keeps_namesakes_separate():
    from unittest.mock import Mock

    first = ("1", "alex@popcre.com", "Alex Lee", "", "", False)
    second = ("2", "other@popcre.com", "Alex Lee", "", "", False)
    conn = Mock()
    conn.execute.return_value.fetchall.side_effect = [
        [first, second], [("1", "Alex@Gmail.com"), ("2", "other@edgeho.me"), ("1", "teams:aad-alex-1")],
    ]
    addresses = [first[1], second[1], "alex@gmail.com", "other@edgeho.me", "guest@gmail.com"]
    facts = {"email:" + a: _facts("email:" + a, "Alex Lee", a) for a in addresses}
    facts["teams:aad-alex-1"] = _facts("teams:aad-alex-1", "Alex Lee")
    facts["teams:unverified-alex"] = _facts("teams:unverified-alex", "Alex Lee")
    facts["clickup:guest"] = _facts("clickup:guest", "Alex")
    merged, aliases, employees = parties.merge_identities(facts, *parties._directory(conn))
    assert employees == {"email:alex@popcre.com": first, "email:other@popcre.com": second}
    assert aliases["email:alex@gmail.com"][0] == "email:alex@popcre.com"
    assert aliases["teams:aad-alex-1"] == ("email:alex@popcre.com", "same_employee")
    assert aliases["teams:unverified-alex"] == ("email:guest@gmail.com", "teams_external_name")
    assert aliases["email:other@edgeho.me"][0] == "email:other@popcre.com"
    assert {"email:guest@gmail.com", "clickup:guest"} <= merged.keys()


def test_delivery_counts_once_per_message_across_aliases():
    from unittest.mock import MagicMock

    conn = MagicMock()
    raw = {"from": _addr("buyer@retail.example"), "toRecipients": [_addr("a@popcre.com")],
           "ccRecipients": [_addr("a@edgeho.me"), _addr("b@popcre.com")]}
    conn.execute.return_value.fetchall.side_effect = [
        [(str(i), "1") for i in range(2)],
        [(str(i), "1", "email", raw, "", None) for i in range(2)],
    ]
    parties._SCANNED.clear()
    merged, _, _ = parties.merge_identities(parties.gather(conn), {}, {}, set(parties.POP_DOMAINS))
    recipient = merged["email:a@popcre.com"]
    assert recipient.received == recipient.origins["email"] == 2
    assert recipient.hears_from == {"email:buyer@retail.example": 2}
    assert merged["email:buyer@retail.example"].sends_to == {"email:a@popcre.com": 2, "email:b@popcre.com": 2}


def test_collect_combines_edits_resets_bots_and_tracks_legacy_totals():
    from unittest.mock import Mock, patch

    a, b = "email:a@popcre.com", "email:a@edgeho.me"
    bot, unsure = "teams:bot", "email:x@retail.example"
    facts = {key: _facts(key, "Test", key[6:]) for key in (a, b, unsure)}
    facts[bot] = _facts(bot, "Fireflies.ai Notetaker")
    facts[unsure].sent = 6
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = (True,)
    old = [(k, "internal", "", "", "Designer", "", "corrected", 1, "", {}, "then", 1) for k in (a, b)]
    old.append((bot, "internal", "", "", "Human", "", "evidence", 1, "", {}, "then", 1))
    old.append((unsure, "external", "", "", "", "", "unknown", 0, "", {}, "then", 5))

    def collect():
        conn.reset_mock()
        conn.execute.return_value.fetchall.side_effect = [
            [], [], [], old, [], [(a, "role", "Buyer"), (b, "organization", "Retail Co")], [],
        ]
        with patch.object(parties, "gather", return_value=facts):
            parties.collect_parties(conn)
        return {args[1][0]: args[1] for args, _ in conn.execute.call_args_list if "INSERT INTO cmap.party (" in args[0]}

    rows = collect()
    assert (rows[a][6], rows[a][17], rows[a][8]) == ("Buyer", "Retail Co", "corrected")
    assert rows[bot][5:9] == ("automated", "", "", "automated")
    profile = json.loads(rows[unsure][11])
    assert profile["responsibilities"]["profiled_total_msgs"] == 5
    old[-1] = (*old[-1][:9], profile, "then", 6)
    facts[unsure].sent += 1
    assert collect()[unsure][-1] is None


def test_correction_resolves_alias_again_after_reading_evidence():
    from unittest.mock import Mock, patch

    from brain.resolve import understanding

    conn = Mock()
    conn.execute.return_value.fetchone.side_effect = [("Name", "", "unknown", "", "", {}), ("id",)]
    key = "teams:guest"
    new_key = "email:guest@retail.example"
    with (
        patch.object(understanding, "resolve_keys", side_effect=[{key: key}, {key: new_key}]),
        patch.object(understanding, "call_json", return_value=({}, "test")),
        patch.object(understanding, "reread_similar", return_value=(0, 0)),
    ):
        understanding.record_correction(conn, kind="party", key=key, field="role", new_value="Buyer")
    writes = [args for args, _ in conn.execute.call_args_list if args[0].startswith(("INSERT", "UPDATE cmap.party"))]
    assert writes[0][1][1] == new_key
    assert writes[1][1] == ("Buyer", new_key)


def test_a_sender_not_synced_yet_keeps_their_name(db):
    raw = {"from": {"user": {"id": "r1-new-user", "displayName": "Nora New"}}}
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, raw) "
        "VALUES ('teams_chat', 'r1-new-item', 'r1-new-thread', %s::jsonb)",
        (json.dumps(raw),),
    )
    for user, restricted, reason in (("restricted", True, None), ("discarded", False, "secret")):
        hidden = {"from": {"user": {"id": f"r1-{user}", "displayName": user}}}
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, raw, restricted_review, drop_reason) "
            "VALUES ('teams_chat', %s, 'r1-new-thread', %s::jsonb, %s, %s)",
            (f"r1-new-{user}", json.dumps(hidden), restricted, reason),
        )
    assert parties.people_context(db, "teams_chat", "r1-new-thread") == "- Nora New — teams:r1-new-user"


def _mail(db, ref, sender, to, text):
    raw = {"from": _addr(sender, "S"), "toRecipients": [_addr(to, "R")]}
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, body_text, raw) "
        "VALUES ('email', %s, %s, now(), %s, %s::jsonb)",
        (ref, ref, text, json.dumps(raw)),
    )
    db.commit()


def _samples(db, key):
    return db.execute(
        "SELECT profile->'sent_samples', profile->'received_samples' FROM cmap.party "
        "WHERE identity_key = %s", (key,),
    ).fetchone()


def _sync(db):
    stats = parties.collect_parties(db)
    db.commit()
    return stats


A, B, C = "email:r1w-a@retail.example", "email:r1w-b@retail.example", "email:r1w-c@retail.example"


def _three_mails(db):
    db.execute("DELETE FROM cmap.intake_item")
    db.execute("DELETE FROM cmap.party WHERE identity_key LIKE 'email:r1w-%'")
    db.commit()
    parties._SCANNED.clear()
    _mail(db, "r1w-open", A[6:], B[6:], "open words")
    _mail(db, "r1w-gone", A[6:], B[6:], "withdrawn words")
    _mail(db, "r1w-alone", C[6:], B[6:], "other withdrawn words")


def test_a_withdrawn_message_leaves_every_profile_at_once(db):
    from brain.intake.retract import retract_intake_item

    _three_mails(db)
    _sync(db)
    assert "withdrawn words" in json.dumps(_samples(db, A))
    assert retract_intake_item(db, "email", "r1w-gone")
    assert retract_intake_item(db, "email", "r1w-alone")
    db.commit()
    # Before any sync: nothing of them is left, in the sender's or the recipient's.
    assert _samples(db, A)[0] == [] and _samples(db, B)[1] == [] and _samples(db, C)[0] == []
    # The next run fills the samples again from what is open.
    _sync(db)
    kept = json.dumps([_samples(db, A), _samples(db, B), _samples(db, C)])
    assert "open words" in kept and "withdrawn words" not in kept


def test_a_message_withdrawn_while_a_sync_reads_does_not_come_back(db, monkeypatch):
    _three_mails(db)
    real = parties.gather

    def gather_then_withdraw(conn):
        facts = real(conn)
        conn.execute("UPDATE cmap.intake_item SET retracted_at = now() WHERE external_id = 'r1w-gone'")
        return facts

    monkeypatch.setattr(parties, "gather", gather_then_withdraw)
    _sync(db)
    assert "withdrawn words" not in json.dumps([_samples(db, A), _samples(db, B)])


def test_someone_with_no_open_message_keeps_no_sample(db):
    _three_mails(db)
    _sync(db)
    # Withdrawn before profiles were cleared at once: nothing emptied C then.
    db.execute("UPDATE cmap.intake_item SET retracted_at = now() WHERE external_id = 'r1w-alone'")
    db.commit()
    assert "other withdrawn words" in json.dumps(_samples(db, C))
    _sync(db)
    assert _samples(db, C) == ([], [])


def test_a_secret_found_later_leaves_every_profile(db):
    from brain.intake.ingest import screen_legacy_rows

    _three_mails(db)
    db.execute(
        "UPDATE cmap.intake_item SET body_text = 'the password: hunter22pass' "
        "WHERE external_id = 'r1w-gone'"
    )
    db.commit()
    _sync(db)
    assert "hunter22pass" in json.dumps(_samples(db, A))
    assert screen_legacy_rows(db, storage=object()) == 1
    assert "hunter22pass" not in json.dumps([_samples(db, A), _samples(db, B)])


def _box(email, *names, staff=""):
    from brain.resolve.own_entry import Mailbox

    return Mailbox("email:" + email, (email,), names, staff)


def test_an_address_leads_to_an_entry_only_when_it_is_one_persons_own():
    from brain.resolve.own_entry import Mailbox, own_name

    said = {
        ("jdoe@shop.example", "Doe, Jane (NYBO)", "jdoe@shop.example"): ("jane doe", "name_fits_address"),
        # A sender's wrong contact card beside the right name.
        ("jane.doe@shop.example", "Jane Doe", "Max Muster"): ("jane doe", "name_fits_address"),
        ("sales7@shop.example", "Jane Doe", "sales7", "Jane"): ("jane doe", "one_name"),
        # The mailbox went from one person to another.
        ("sales7@shop.example", "Jane Doe", "Iris"): ("", "several_names"),
        ("sales7@shop.example", "Jane Doe", "Max Muster"): ("", "several_names"),
        ("info@shop.example", "Jane Doe"): ("", "shared_mailbox"),
        ("jane@shop.example", "Jane"): ("", "no_full_name"),
        ("both@shop.example", "Jane Doe and Max Muster"): ("", "no_full_name"),
    }
    for (email, *names), expected in said.items():
        assert own_name(_box(email, *names)) == expected, (email, names)
    # A shared mailbox stays shared when the staff directory has it under one name.
    assert own_name(_box("info@popcre.com", staff="Jane Doe")) == ("", "shared_mailbox")
    both = Mailbox("k", ("jdoe@popcre.com", "info@popcre.com"), (), "Jane Doe")
    assert own_name(both) == ("jane doe", "directory")


def test_a_name_at_two_companies_or_under_two_entries_is_only_listed():
    from brain.resolve.own_entry import entries_by_name, own_entries

    entries = entries_by_name([
        ("jane doe", "e1"), ("eric chan", "e2"), ("max muster", "e3"), ("max muster", "e4"),
        ("ann lee", "e5"), ("bo ray", "e6"), ("cy fox", "e7"),
    ])
    found = own_entries(
        [
            _box("jane.doe@shop.example", "Jane Doe"),
            _box("sunny77@gmail.com", "Jane Doe"),
            _box("ericchan@one.example", "Eric Chan"),
            _box("echan@two.com.cn", "Eric Chan"),
            _box("max.muster@shop.example", "Max Muster"),
            _box("no.body@shop.example", "No Body"),
            _box("alee@popcre.com", "Ann Lee", staff="Ann Lee"),
            _box("alee@edgeho.me", "Ann Lee", staff="Ann Lee"),
            _box("ann@elsewhere.example", "Ann Lee"),
            _box("bo.ray@popcre.com", "Bo Ray", staff="Bo Ray"),
            _box("bray@popcre.com", "Bo Ray", staff="Bo Ray"),
            _box("cy.fox@popcre.com", "Cy Fox", staff="Cy Fox"),
            _box("cfox@popcre.com", "Cy Fox"),
        ],
        entries,
    )
    assert {key[6:]: value for key, value in found.items()} == {
        "jane.doe@shop.example": ("e1", "name_fits_address"),
        "sunny77@gmail.com": ("e1", "one_name"),
        "ericchan@one.example": (None, "same_name_elsewhere"),
        "echan@two.com.cn": (None, "same_name_elsewhere"),
        "max.muster@shop.example": (None, "several_entries"),
        "no.body@shop.example": (None, "no_entry"),
        "alee@popcre.com": ("e5", "directory"),
        "alee@edgeho.me": ("e5", "directory"),
        "ann@elsewhere.example": (None, "same_name_elsewhere"),
        "bo.ray@popcre.com": (None, "same_name_elsewhere"),
        "bray@popcre.com": (None, "same_name_elsewhere"),
        "cy.fox@popcre.com": ("e7", "directory"),
        "cfox@popcre.com": ("e7", "name_fits_address"),
    }


def test_a_sync_connects_an_address_and_takes_it_back_when_the_name_is_shared(db):
    db.execute("DELETE FROM cmap.intake_item")
    db.execute("DELETE FROM cmap.party WHERE identity_key LIKE '%@r1own.example'")
    entity_id = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) VALUES ('Person', 'Jane Ownbox') "
        "RETURNING id"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, lang, source) "
        "VALUES (%s, 'Person', 'jane ownbox', 'en', 'resolve')",
        (entity_id,),
    )

    def mail(ref, sender, name):
        raw = {"from": _addr(sender, name), "toRecipients": []}
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, body_text, raw) "
            "VALUES ('email', %s, %s, now(), 'words', %s::jsonb)",
            (ref, ref, json.dumps(raw)),
        )
        db.commit()

    def entry():
        parties._SCANNED.clear()
        _sync(db)
        return db.execute(
            "SELECT person_entity_id, profile->>'entry_reason' FROM cmap.party "
            "WHERE identity_key = 'email:sales7@r1own.example'"
        ).fetchone()

    mail("r1own-1", "sales7@r1own.example", "Jane Ownbox")
    assert entry() == (entity_id, "one_name")
    # Somebody marks the address as automated: no person has it any more.
    marked = "UPDATE cmap.party SET side = %s, role_basis = %s WHERE email = 'sales7@r1own.example'"
    db.execute(marked, ("automated", "corrected"))
    assert entry() == (None, "automated")
    db.execute(marked, ("external", "unknown"))
    mail("r1own-2", "sales7@r1own.example", "Max Otherman")
    assert entry() == (None, "several_names")
