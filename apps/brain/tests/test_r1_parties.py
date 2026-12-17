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
