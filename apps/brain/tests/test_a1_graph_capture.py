from brain.eval import a1_graph_capture as cap


class _Conn:
    def __init__(self, replay, roster, oracle):
        self.replay, self.roster, self.oracle = replay, roster, oracle

    def execute(self, sql, params=None):
        class R:
            def __init__(self, rows):
                self.rows = rows

            def fetchall(self):
                return self.rows

        if sql is cap.REPLAY_SQL:
            return R(self.replay)
        if sql is cap.ROSTER_SQL:
            return R([(e,) for e in self.roster])
        return R(self.oracle.get(params[0], []))


def _raw(cid, frm, to):
    return {
        "conversationId": cid,
        "from": {"emailAddress": {"address": frm}},
        "toRecipients": [{"emailAddress": {"address": to}}],
    }


def test_capture_counts_without_leaking_ids():
    replay = [
        ("1", _raw("c1", "a@pop.com", "x@ext.com")),
        ("2", _raw("c2", "ext@x.com", "B@pop.com")),
    ]
    oracle = {"c1": [("<m1>", False), ("<m9>", False)], "c2": [("<m3>", True)]}
    source = {
        ("a@pop.com", "c1"): [
            {"internetMessageId": "<m1>"},
            {"internetMessageId": "<m2>"},
            {"isDraft": True},
        ],
        ("b@pop.com", "c2"): [{"internetMessageId": "<m3>"}],
    }

    def lookup(box, cid):
        return source[(box, cid)]

    r = cap.capture(_Conn(replay, ["a@pop.com", "b@pop.com"], oracle), lookup)
    assert r["replay_count"] == 2 and r["replay_matches_manifest"] is False
    assert (
        r["mailbox_lookups"] == 2
        and r["source_copies"] == 3
        and r["source_unique"] == 3
    )
    assert (
        r["matched"] == 1
        and r["missing_in_oracle"] == 1
        and r["in_oracle_not_at_source"] == 1
    )
    assert r["oracle_retracted_unique"] == 1
    assert "<m1>" not in str(r)


def test_lookup_failure_is_counted_not_fatal():
    replay = [("1", _raw("c1", "a@pop.com", "z@ext.com"))]

    def lookup(box, cid):
        raise TimeoutError

    r = cap.capture(_Conn(replay, ["a@pop.com"], {}), lookup)
    assert r["lookup_failures"] == {"TimeoutError": 1} and r["source_unique"] == 0
