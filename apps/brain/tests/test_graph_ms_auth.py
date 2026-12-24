"""GraphAuth re-mints once on HTTP 401 (#768 email auth_expired flaps)."""

import httpx

from brain import graph_ms


def test_graph_auth_remints_once_on_401(monkeypatch):
    tokens = iter(["old", "new"])
    monkeypatch.setattr(graph_ms, "graph_token", lambda: next(tokens))
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["Authorization"])
        return httpx.Response(401 if len(seen) == 1 else 200, json={})

    with httpx.Client(auth=graph_ms.GraphAuth(), transport=httpx.MockTransport(handler)) as c:
        assert c.get("https://graph.microsoft.com/v1.0/me").status_code == 200
    assert seen == ["Bearer old", "Bearer new"]


def test_graph_auth_second_401_surfaces(monkeypatch):
    monkeypatch.setattr(graph_ms, "graph_token", lambda: "t")
    with httpx.Client(
        auth=graph_ms.GraphAuth(), transport=httpx.MockTransport(lambda r: httpx.Response(401))
    ) as c:
        assert c.get("https://graph.microsoft.com/v1.0/me").status_code == 401
