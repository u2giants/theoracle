import logging

import httpx
import pytest

from brain.eval import a1_graph_capture as cap


class _Conn:
    def __init__(self, replay, roster, oracle):
        self.replay, self.roster, self.oracle = replay, roster, oracle
        self.in_transaction = False

    def commit(self):
        self.in_transaction = False

    def execute(self, sql, params=None):
        self.in_transaction = True

        class R:
            def __init__(self, rows):
                self.rows = rows

            def fetchall(self):
                return self.rows

        if sql is cap.REPLAY_SQL:
            return R(self.replay)
        if sql is cap.ROSTER_SQL:
            return R([(e,) for e in self.roster])
        if sql is cap.GLOBAL_SQL:
            return R([(m, a) for m, a in getattr(self, "held", []) if m in params[0]])
        if sql is cap.CONV_SQL:
            convs = getattr(self, "convs", {})
            return R([(m, convs[m]) for m in params[0] if m in convs])
        if sql.startswith("SET LOCAL"):
            return R([])
        if sql is cap.WINDOW_SQL:
            # (mailbox, start, watermark[, start recorded by the collector])
            return R([(*w, True)[:4] for w in getattr(self, "windows", [])])
        return R([(c, m, r) for c in params[0] for m, r in self.oracle.get(c, [])])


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


@pytest.mark.parametrize("partial", [False, True])
def test_only_complete_searches_can_confirm_source_absence(partial):
    replay = [("1", _raw("c1", "a@pop.com", "b@pop.com"))]
    oracle = {"c1": [("unverified", False)]}

    def lookup(box, cid):
        if not partial:
            return []
        if box == "b@pop.com":
            raise TimeoutError
        return [{"internetMessageId": "found"}]

    r = cap.capture(_Conn(replay, ["a@pop.com", "b@pop.com"], oracle), lookup)
    assert r["in_oracle_not_at_source"] == (0 if partial else 1)
    assert r["conversations_found_at_source"] == (1 if partial else 0)
    assert r["lookup_failures"] == ({"TimeoutError": 1} if partial else {})


def test_graph_lookup_filters_folders_and_keeps_urls_out_of_logs(caplog):
    def respond(request):
        endpoint = request.url.path.rsplit("/", 1)[-1]
        if endpoint == "messages":
            assert "parentFolderId" in request.url.params["$select"]
            return httpx.Response(
                200,
                json={
                    "value": [
                        {"id": folder, "parentFolderId": folder}
                        for folder in ("inbox", "junkemail", "deleteditems")
                    ]
                },
            )
        return httpx.Response(200, json={"id": endpoint})

    with (
        caplog.at_level(logging.INFO, logger="httpx"),
        httpx.Client(transport=httpx.MockTransport(respond)) as client,
    ):
        messages = cap._graph_lookup(client)("a@pop.com", "private-conversation")
        client.get("https://example.com/inbox")

    assert [message["id"] for message in messages] == ["inbox"]
    assert "a@pop.com" not in caplog.text
    assert "private-conversation" not in caplog.text
    assert "https://example.com/inbox" in caplog.text


@pytest.mark.parametrize("timeout", [True, False])
def test_optional_folder_failure_preserves_messages(timeout):
    def respond(request):
        endpoint = request.url.path.rsplit("/", 1)[-1]
        if endpoint == "messages":
            messages = [
                {"id": folder, "parentFolderId": folder}
                for folder in ("inbox", "archive", "deleteditems")
            ]
            return httpx.Response(200, json={"value": messages})
        if endpoint == "inbox":
            if timeout:
                raise httpx.ReadTimeout("timeout")
            return httpx.Response(429)
        return httpx.Response(200, json={"id": endpoint})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        messages = cap._graph_lookup(client)("a@pop.com", "c1")
    assert [(m["id"], m["_folder"]) for m in messages] == [
        ("inbox", "unknown"),
        ("archive", "archive"),
    ]


@pytest.mark.parametrize("status, expected", [(200, True), (429, None)])
def test_collector_probe_keeps_requests_private_and_replays_mailbox_state(
    monkeypatch, caplog, status, expected
):
    from datetime import UTC, datetime
    from unittest.mock import Mock

    from brain import graph_ms
    from brain.intake import collect, graph_mail

    box = "private@example.com"
    mid = "<private-message@example.com>"
    tracked = [("prior-copy", "<prior@example.com>", False, None, 1)]
    conn = Mock()
    baseline = Mock(return_value=(tracked, None))
    monkeypatch.setattr(collect, "_mail_baseline", baseline)
    monkeypatch.setattr(graph_ms, "graph_token", lambda: "fake-token")

    def respond(request):
        if "$filter" in request.url.params:
            return httpx.Response(status, json={"value": [{"id": "private-copy"}]})
        return httpx.Response(200, json={"id": "private-copy"})

    client = httpx.Client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client)

    def reconcile(client, mailbox, since, stats, copies, floor):
        conn.commit.assert_called_once()
        assert mailbox == box and copies == tracked
        assert since == datetime(2026, 12, 2, 11, 45, tzinfo=UTC)
        assert floor == datetime(2026, 12, 1, tzinfo=UTC)
        client.get(f"{graph_ms.GRAPH}/users/{box}/messages")
        return [], {"private-copy"}

    monkeypatch.setattr(graph_mail, "reconcile_mailbox", reconcile)
    row = {
        "internet_message_id": mid,
        "copies": [
            {
                "mailbox": box,
                "window_start": "2026-12-01T00:00:00+00:00",
                "watermark": "2026-12-02T12:00:00+00:00",
            }
        ],
    }
    with caplog.at_level(logging.INFO, logger="httpx"):
        (probe,) = cap._collector_probe(conn, row)

    baseline.assert_called_once_with(conn, box)
    assert probe["list_status"] == status
    assert probe["list_hits"] == (1 if expected else None)
    assert probe["inventory_has_it"] is expected
    assert "error" not in probe
    assert not caplog.records


@pytest.mark.parametrize("stored_cid, other_threads", [("c1", 0), ("c2", 1)])
def test_missing_mail_is_split_by_collection_window(stored_cid, other_threads):
    from datetime import UTC, datetime

    replay = [("1", _raw("c1", "a@pop.com", "x@ext.com"))]
    conn = _Conn(replay, ["a@pop.com"], {"c1": [("<kept>", False)]})
    conn.windows = [
        (
            "a@pop.com",
            datetime(2026, 9, 1, tzinfo=UTC),
            datetime(2026, 12, 1, tzinfo=UTC),
        )
    ]
    source = [
        {"internetMessageId": "<kept>", "receivedDateTime": "2026-10-01T00:00:00Z"},
        {"internetMessageId": "<old>", "receivedDateTime": "2026-06-01T00:00:00Z"},
        {
            "internetMessageId": "<lost>",
            "receivedDateTime": "2026-10-05T00:00:00Z",
            "createdDateTime": "2026-10-05T02:00:00Z",
            "_folder": "archive",
        },
        {
            "internetMessageId": "<Moved>",
            "receivedDateTime": "2026-10-06T00:00:00Z",
            "createdDateTime": "2026-10-06T00:01:00Z",
            "_folder": "inbox",
        },
        {"internetMessageId": "<new>", "receivedDateTime": "2026-12-05T00:00:00Z"},
    ]
    conn.convs = {"moved": [stored_cid]}
    r = cap.capture(conn, lambda box, cid: source)
    assert r["missing_in_oracle"] == 4
    assert (
        r["missing_before_window"],
        r["missing_in_window"],
        r["missing_after_last_pass"],
    ) == (
        1,
        2,
        1,
    )
    assert r["missing_in_window_by_month"] == {"2026-10": 2}
    assert r["missing_before_window_extra_days"] == {"<=180": 1}
    assert r["missing_in_window_trace"] == {
        "count": 2,
        "stored_under_other_thread": other_threads,
        "arrived_over_15m_after_received": 1,
        "lag_unknown": 0,
        "lag_hours_median": 1.01,
        "by_folder": {"archive": 1, "inbox": 1},
    }
    assert "lost" not in str(r)
    p = cap.capture(conn, lambda box, cid: source, private=True)
    rows = p.pop("_private_in_window_missing")
    assert [x["internet_message_id"] for x in rows] == ["<Moved>", "<lost>"]
    assert rows[1]["mailboxes"] == ["a@pop.com"] and rows[1]["folders"] == ["archive"]
    assert "lost" not in str(p)


def test_message_held_under_another_conversation_is_matched():
    """#768 B1: Oracle filing a message under another thread is not loss."""
    replay = [
        ("1", _raw("c1", "a@pop.com", "x@ext.com")),
        ("2", _raw("c2", "b@pop.com", "x@ext.com")),
    ]
    conn = _Conn(replay, ["a@pop.com", "b@pop.com"], {"c2": [("<gone@x>", True)]})
    conn.held = [("elsewhere@x", True)]
    conn.convs = {"elsewhere@x": ["c1"], "gone@x": ["c2"]}
    source = [
        {"internetMessageId": "<Elsewhere@X>"},
        {"internetMessageId": "<gone@x>"},
        {"internetMessageId": "<lost@x>"},
    ]
    source_by_conversation = {"c1": source, "c2": [source[0]]}
    r = cap.capture(conn, lambda box, cid: source_by_conversation[cid])
    assert r["matched"] == 1 and r["matched_retracted_only"] == 1
    assert r["missing_in_oracle"] == 1 and r["missing_per_conversation_match"] == 3
    assert r["held_under_other_key"] == {
        "same_conversation_id_format_differs": 1,
        "stored_under_different_conversation": 1,
    }


def test_missing_mail_uses_each_copys_mailbox_window():
    from datetime import UTC, datetime

    early, late = "a@pop.com", "b@pop.com"
    conn = _Conn([("1", _raw("c1", early, late))], [early, late], {})
    conn.windows = [
        (early, datetime(2026, 9, 1, tzinfo=UTC), datetime(2026, 10, 1, tzinfo=UTC)),
        (late, datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC)),
    ]

    def lookup(box, _cid):
        return [
            {"internetMessageId": "<gap>", "receivedDateTime": "2026-10-15T00:00:00Z"},
            {
                "internetMessageId": "<covered>",
                "receivedDateTime": "2026-09-15T00:00:00Z"
                if box == early
                else "2026-11-15T00:00:00Z",
                "id": "early-id" if box == early else "late-id",
                "_folder": "archive" if box == early else "inbox",
            },
            {
                "internetMessageId": "<one-copy>",
                "receivedDateTime": "2026-10-15T00:00:00Z"
                if box == early
                else "2026-11-15T00:00:00Z",
                "id": "outside-id" if box == early else "inside-id",
                "_folder": "archive" if box == early else "inbox",
            },
        ]

    result = cap.capture(conn, lookup, private=True)
    assert result["missing_in_window"] == 2
    assert result["missing_window_unknown"] == 1
    assert result["missing_in_window_by_month"] == {"2026-09": 1, "2026-11": 1}
    assert result["missing_in_window_trace"]["by_folder"] == {
        "archive+inbox": 1,
        "inbox": 1,
    }
    covered, one_copy = result["_private_in_window_missing"]
    assert covered["internet_message_id"] == "<covered>"
    assert [(c["mailbox"], c["graph_id"], c["folder"]) for c in covered["copies"]] == [
        (early, "early-id", "archive"),
        (late, "late-id", "inbox"),
    ]
    assert one_copy["internet_message_id"] == "<one-copy>"
    assert one_copy["graph_ids"] == ["inside-id"]


def test_a1_classifies_same_exchange_conversation_other_mailbox():
    import base64

    def _ex_cid(mailbox_guid: str, suffix_byte: int) -> str:
        raw = b"\x00\x04\x24\x00" + mailbox_guid.encode("ascii") + b"\x00\x10\x00" + bytes([suffix_byte]) * 16
        return base64.urlsafe_b64encode(raw).decode("ascii")

    cid_a = _ex_cid("11111111-2222-3333-4444-555555555555", 0xAB)
    cid_b = _ex_cid("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", 0xAB)
    replay = [("1", _raw(cid_a, "a@pop.com", "b@pop.com"))]
    conn = _Conn(replay, ["a@pop.com", "b@pop.com"], {})
    conn.held = [("shared@x", True)]
    conn.convs = {"shared@x": [cid_b]}
    source = [{"internetMessageId": "<shared@x>", "conversationId": cid_a}]
    r = cap.capture(conn, lambda box, cid: source)
    assert r["matched"] == 1
    assert r["held_under_other_key"] == {
        "same_exchange_conversation_other_mailbox": 1
    }


def test_message_id_variants_count_once_on_both_sides():
    replay = [("1", _raw("c1", "a@pop.com", "x@ext.com"))]
    conn = _Conn(replay, ["a@pop.com"], {"c1": [("<Mail@X>", False), ("MAIL@X", False)]})
    conn.held = [("mail@x", True)]
    source = [{"internetMessageId": "mail@x"}, {"internetMessageId": " <mail@X> "}]
    result = cap.capture(conn, lambda box, cid: source)
    assert result["source_copies"] == 2
    assert result["source_unique"] == result["oracle_active_unique"] == 1
    assert result["matched"] == 1
    assert result["in_oracle_not_at_source"] == result["missing_in_oracle"] == 0


def test_read_transaction_is_closed_before_each_graph_lookup():
    """#1698: a slow lookup must never hold a database snapshot open."""
    conn = _Conn([("1", _raw("c1", "a@pop.com", "b@pop.com"))], ["a@pop.com", "b@pop.com"], {})
    states = []

    def lookup(_box, _cid):
        states.append(conn.in_transaction)
        return []

    cap.capture(conn, lookup)
    assert states == [False, False]


@pytest.mark.parametrize(
    "when, start, mark, recorded, expected",
    [
        ("2026-08-01", "2026-09-01", "2026-12-01", True, "before"),
        # An estimated start is only the latest it can have been.
        ("2026-08-01", "2026-09-01", "2026-12-01", False, "unknown"),
        ("2026-10-01", "2026-09-01", "2026-12-01", False, "in_window"),
        ("2026-12-05", None, "2026-12-01", False, "after"),
        ("2026-10-01", "2026-09-01", None, True, "unknown"),
        (None, "2026-09-01", "2026-12-01", True, "unknown"),
    ],
)
def test_window_position_never_claims_more_than_the_dates_show(
    when, start, mark, recorded, expected
):
    dates = [cap._parse_ts(f"{d}T00:00:00Z" if d else None) for d in (when, start, mark)]
    assert cap._window_position(*dates, recorded=recorded) == expected


def test_window_start_is_the_recorded_one_after_the_window_shrinks(db):
    """#1437: cutting 90 days to 30 later must not move the start already covered."""
    employee = "00000000-0000-4000-8000-0000000000a1"
    db.execute("DELETE FROM cmap.intake_roster WHERE employee_id = %s", (employee,))
    db.execute(
        "INSERT INTO cmap.intake_roster (employee_id, email, display_name, origins, active, "
        "backfill_days, backfill_done_at) VALUES (%s, 'Win@test.invalid', 'W', '{email}', true, "
        "30, '2026-12-01T06:00:00Z')",
        (employee,),
    )

    def window():
        rows = db.execute(cap.WINDOW_SQL).fetchall()
        return next(r for r in rows if r[0] == "win@test.invalid")

    assert window()[1] == cap._parse_ts("2026-11-01T06:00:00Z") and window()[3] is False
    changed = db.execute(
        "UPDATE cmap.connector_state SET cursor = cursor || jsonb_build_object("
        "%s::text, '2026-09-02T00:00:00+00:00') WHERE origin = 'email'",
        (f"mail_floor:{employee}:90",),
    )
    assert changed.rowcount == 1
    assert window()[1] == cap._parse_ts("2026-09-02T00:00:00Z") and window()[3] is True
    db.rollback()
