"""GraphAuth re-mints once on HTTP 401 (#768 email auth_expired flaps)."""

from unittest.mock import MagicMock, Mock

import httpx
import pytest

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


@pytest.mark.parametrize("redirect", [False, True])
def test_presigned_download_omits_graph_auth(monkeypatch, redirect):
    from brain.intake import message_files

    monkeypatch.setattr(graph_ms, "graph_token", lambda: "token")
    url = "https://contoso.sharepoint.com/download?sig=abc"
    metadata = {"id": "item", "parentReference": {"driveId": "drive"}}
    if not redirect:
        metadata["@microsoft.graph.downloadUrl"] = url

    def handler(request):
        if request.url.host == "graph.microsoft.com":
            assert redirect and request.headers["Authorization"] == "Bearer token"
            return httpx.Response(302, headers={"Location": url})
        assert str(request.url) == url
        assert "Authorization" not in request.headers
        return httpx.Response(200, content=b"file")

    ref = message_files.FileRef("ref", "link", "", metadata=metadata)
    with httpx.Client(
        auth=graph_ms.GraphBatchAuth(), transport=httpx.MockTransport(handler),
        headers={"Authorization": "Bearer default"},
    ) as client:
        assert message_files._fetch_shared(client, ref, 100) == ("", b"file")


@pytest.mark.parametrize("refresh", [False, True])
@pytest.mark.parametrize("files", [False, True])
def test_sign_in_failure_preserves_pending_mail(monkeypatch, refresh, files):
    from brain.intake import collect, message_files

    pool = MagicMock()
    conn = pool.connection.return_value.__enter__.return_value
    monkeypatch.setattr(collect, "get_pool", lambda settings: pool)
    tokens = (["expired"] if refresh else []) + [httpx.ConnectError("offline")]
    monkeypatch.setattr(graph_ms, "graph_token", Mock(side_effect=tokens))
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda self, req: httpx.Response(401))
    result = conn.execute.return_value
    if files:
        result.fetchall.return_value = [("id", "email", "ref", "thread", {})]
        result.fetchone.return_value = ("mailbox", "provider")
        record = Mock()
        monkeypatch.setattr(message_files, "_record", record)
        assert collect.run_message_files(object()) == {"deferred": "GraphTokenError"}
        record.assert_not_called()
        conn.commit.assert_called_once()  # pending selection only
    else:
        result.fetchone.return_value = (None,)
        result.fetchall.side_effect = [[("id", "mailbox", "provider", "text")], []]
        with pytest.raises(graph_ms.GraphTokenError):
            collect.run_mail_body_backfill(object())
        conn.commit.assert_not_called()
