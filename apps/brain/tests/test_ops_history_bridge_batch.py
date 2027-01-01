"""Offline regression tests for history bridge selection and withdrawal."""

from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from ops import history_bridge
from ops.history_bridge import bridge_messages


@pytest.mark.parametrize("origins", ["teams", "email,teams", "", "clickup,"])
def test_history_bridge_invalid_origins_stop_before_import(origins: str) -> None:
    with patch.object(history_bridge, "connect") as connect:
        with pytest.raises(SystemExit) as error:
            history_bridge.main(["--origins", origins])
        assert error.value.code == 2
        with pytest.raises(ValueError):
            history_bridge.run_bridge(message_origins=origins.split(","))
        connect.assert_not_called()


@pytest.mark.parametrize("withdrawal", ["item", "last_copy", "one_copy"])
def test_history_bridge_withdrawal_during_preparation(withdrawal: str) -> None:
    conn = MagicMock()
    iid = uuid4()
    locked = False

    def execute(sql: str, params: Any = None) -> MagicMock:
        nonlocal locked
        result = MagicMock()
        if "pg_advisory_xact_lock" in sql:
            locked = True
        elif "FROM cmap.intake_item" in sql:
            assert "i.retracted_at IS NULL" in sql
            if locked:
                assert params == ("email", [iid])
                result.fetchall.return_value = [] if withdrawal == "item" else [(iid,)]
            else:
                result.fetchall.return_value = [
                    (iid, "mail-1", "thread", "Sender", datetime.now(UTC), "Ship sample.", {})
                ]
        elif "FROM cmap.mail_occurrence" in sql:
            assert "removed_at IS NULL" in sql and "DISTINCT FROM 'denied'" in sql
            copies = [(iid, "t", "a", "first"), (iid, "t", "b", "second")]
            if locked:
                copies = copies[1:] if withdrawal == "one_copy" else []
            result.fetchall.return_value = copies
        elif "FROM ops.evidence_item" in sql:
            result.fetchall.return_value = [("mail", "mail-1", 7, False)]
        else:
            pytest.fail(f"Unexpected write or query: {sql}")
        return result

    conn.execute.side_effect = execute
    counts = bridge_messages(conn, limit=1, origins=("email",))
    assert locked
    writes = conn.cursor.return_value.__enter__.return_value.executemany
    if withdrawal == "one_copy":
        assert counts == (0, 0, 1, 1)
        assert [row[:3] for row in writes.call_args.args[1]] == [(7, "t:b", "second")]
    else:
        assert counts == (0, 0, 0, 1)
        writes.assert_not_called()
