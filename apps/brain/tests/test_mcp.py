"""#768 Phase 7: the read-only Company Map MCP endpoint."""

from __future__ import annotations

from typing import Any

import pytest

from brain.api import mcp as mcp_mod
from brain.config import get_settings

MCP_TOKEN = "mcp-test-token"
SHARED_TOKEN = "brain-test-token"


@pytest.fixture()
def mcp_env(monkeypatch: pytest.MonkeyPatch, db: Any) -> dict[str, str]:
    monkeypatch.setenv("ORACLE_MCP_TOKEN", MCP_TOKEN)
    get_settings.cache_clear()
    db.execute("TRUNCATE cmap.mcp_usage")
    db.commit()
    yield {"authorization": f"Bearer {MCP_TOKEN}"}
    get_settings.cache_clear()


def rpc(client: Any, headers: dict[str, str], method: str, params: Any = None, msg_id: int = 1) -> Any:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        body["params"] = params
    return client.post("/mcp", json=body, headers=headers)


def call(client: Any, headers: dict[str, str], tool: str, args: dict[str, Any] | None = None) -> Any:
    return rpc(client, headers, "tools/call", {"name": tool, "arguments": args or {}}).json()


def test_mcp_rejects_missing_wrong_and_brain_shared_token(
    client: Any, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    monkeypatch.delenv("ORACLE_MCP_TOKEN", raising=False)
    get_settings.cache_clear()
    assert client.post("/mcp", json=body, headers={"authorization": f"Bearer {MCP_TOKEN}"}).status_code == 503

    monkeypatch.setenv("ORACLE_MCP_TOKEN", MCP_TOKEN)
    get_settings.cache_clear()
    assert client.post("/mcp", json=body).status_code == 401
    assert client.post("/mcp", json=body, headers={"authorization": "Bearer wrong"}).status_code == 401
    assert client.post("/mcp", json=body, headers={"authorization": MCP_TOKEN}).status_code == 401
    assert client.post("/mcp", json=body, headers={"authorization": "Bearer "}).status_code == 401
    shared = client.post("/mcp", json=body, headers={"authorization": f"Bearer {SHARED_TOKEN}"})
    assert shared.status_code == 401
    assert "BRAIN_SHARED_TOKEN" in shared.json()["detail"]
    # The internal header pair never opens MCP either.
    assert client.post("/mcp", json=body, headers={"x-brain-token": SHARED_TOKEN}).status_code == 401
    assert client.get("/mcp").status_code == 401
    ok = client.post("/mcp", json=body, headers={"authorization": f"Bearer {MCP_TOKEN}"})
    assert ok.status_code == 200
    # A misconfigured MCP token equal to the shared token is refused outright.
    monkeypatch.setenv("ORACLE_MCP_TOKEN", SHARED_TOKEN)
    get_settings.cache_clear()
    assert client.post("/mcp", json=body, headers={"authorization": f"Bearer {SHARED_TOKEN}"}).status_code == 503
    get_settings.cache_clear()


def test_mcp_initialize_and_protocol(client: Any, mcp_env: dict[str, str]) -> None:
    init = rpc(client, mcp_env, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}}).json()
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert init["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert init["result"]["serverInfo"]["name"] == "oracle-company-map"
    note = client.post(
        "/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=mcp_env
    )
    assert note.status_code == 202
    assert rpc(client, mcp_env, "ping").json()["result"] == {}
    assert rpc(client, mcp_env, "resources/write").json()["error"]["code"] == mcp_mod.METHOD_NOT_FOUND
    bad = client.post("/mcp", content=b"{not json", headers={**mcp_env, "content-type": "application/json"})
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == mcp_mod.PARSE_ERROR
    assert client.post("/mcp", json={"id": 1, "method": "ping"}, headers=mcp_env).json()["error"]["code"] == (
        mcp_mod.INVALID_REQUEST
    )
    assert client.get("/mcp", headers=mcp_env).status_code == 405
    batch = client.post(
        "/mcp",
        json=[
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        ],
        headers=mcp_env,
    ).json()
    assert batch == [{"jsonrpc": "2.0", "id": 1, "result": {}}]


def test_mcp_tools_list_exact_five_readonly(client: Any, mcp_env: dict[str, str]) -> None:
    tools = rpc(client, mcp_env, "tools/list").json()["result"]["tools"]
    assert [t["name"] for t in tools] == [
        "health",
        "list_capabilities",
        "tool_search",
        "get_capability_details",
        "invoke_tool",
    ]
    assert all(t["annotations"]["readOnlyHint"] is True for t in tools)
    # Registered capabilities stay hidden from tools/list.
    assert not {t["name"] for t in tools} & set(mcp_mod.CAPABILITIES)
    health = call(client, mcp_env, "health")["result"]["structuredContent"]
    assert health["status"] == "ok" and health["read_only"] is True
    unknown = call(client, mcp_env, "delete_everything")
    assert unknown["error"]["code"] == mcp_mod.INVALID_PARAMS
    missing = call(client, mcp_env, "invoke_tool", {"name": "no_such_capability"})
    assert missing["error"]["code"] == mcp_mod.INVALID_PARAMS


def test_mcp_daily_call_and_spend_ceiling_blocks_answer_tool_only(
    client: Any, mcp_env: dict[str, str], monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    def answer(args: dict[str, Any]) -> dict[str, Any]:
        return {"answer": "synthetic", "_estimated_usd": 2.0}

    def lookup(args: dict[str, Any]) -> dict[str, Any]:
        return {"rows": []}

    monkeypatch.setitem(
        mcp_mod.CAPABILITIES,
        "zz_test_answer",
        mcp_mod.Capability("zz_test_answer", "Synthetic answer tool.", {}, answer, costly=True),
    )
    monkeypatch.setitem(
        mcp_mod.CAPABILITIES,
        "zz_test_lookup",
        mcp_mod.Capability("zz_test_lookup", "Synthetic lookup tool.", {}, lookup),
    )
    monkeypatch.setenv("ORACLE_MCP_MAX_USD_PER_DAY", "3.00")
    monkeypatch.setenv("ORACLE_MCP_MAX_CALLS_PER_DAY", "8")
    get_settings.cache_clear()

    # Spend ceiling: two $2 answers pass the $3 check only while under it.
    for _ in range(2):
        ok = call(client, mcp_env, "invoke_tool", {"name": "zz_test_answer"})
        assert ok["result"]["structuredContent"] == {"answer": "synthetic"}
    blocked = call(client, mcp_env, "invoke_tool", {"name": "zz_test_answer"})
    assert blocked["error"]["code"] == mcp_mod.CEILING_HIT
    assert "spend ceiling" in blocked["error"]["message"]
    assert "result" in call(client, mcp_env, "invoke_tool", {"name": "zz_test_lookup"})

    # Call ceiling: reset spend, push calls to the limit.
    db.execute("UPDATE cmap.mcp_usage SET estimated_usd = 0, calls = 8")
    db.commit()
    blocked = call(client, mcp_env, "invoke_tool", {"name": "zz_test_answer"})
    assert blocked["error"]["code"] == mcp_mod.CEILING_HIT
    assert "call ceiling" in blocked["error"]["message"]
    assert "result" in call(client, mcp_env, "invoke_tool", {"name": "zz_test_lookup"})
    assert "result" in call(client, mcp_env, "health")

    # A new UTC day starts clean.
    db.execute("UPDATE cmap.mcp_usage SET day = day - 1")
    db.commit()
    assert "result" in call(client, mcp_env, "invoke_tool", {"name": "zz_test_answer"})
    get_settings.cache_clear()
