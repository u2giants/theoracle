from brain.resolve.parties import item_parties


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
