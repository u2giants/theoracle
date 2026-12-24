"""#768: the Teams bot never re-registers a disabled (departed) person."""

from __future__ import annotations

from typing import Any

from brain.interview import inbound


class _Cur:
    def __init__(self, row: Any) -> None:
        self.row = row

    def fetchone(self) -> Any:
        return self.row


class _Conn:
    def __init__(self, existing: bool) -> None:
        self.existing = existing
        self.sql: list[str] = []

    def execute(self, sql: str, params: Any = None) -> _Cur:
        self.sql.append(sql)
        if sql.startswith("SELECT 1"):
            return _Cur((1,) if self.existing else None)
        return _Cur(("new-id",))

    def commit(self) -> None:
        pass


def test_disabled_row_blocks_registration() -> None:
    conn = _Conn(existing=True)
    addr = f"gone@{inbound.TENANT_EMAIL_DOMAIN}"
    assert inbound._ensure_employee(conn, addr, "Gone") is None
    assert not any("INSERT" in s for s in conn.sql)


def test_unknown_tenant_sender_is_registered() -> None:
    conn = _Conn(existing=False)
    addr = f"new@{inbound.TENANT_EMAIL_DOMAIN}"
    assert inbound._ensure_employee(conn, addr, "New") == ("new-id", "New", None)
