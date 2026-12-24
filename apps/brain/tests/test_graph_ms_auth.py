"""GraphAuth re-mints once on HTTP 401 (#768 email auth_expired flaps)."""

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
def test_presigned_download_never_gets_the_graph_token(monkeypatch, redirect):
    """#1831: a download link on another host is fetched without the Graph token."""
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
    with httpx.Client(auth=graph_ms.GraphAuth(), transport=httpx.MockTransport(handler)) as c:
        assert message_files._fetch_shared(c, ref, 100) == ("", b"file")


def _status_error(status: int, url: str) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", url)
    return httpx.HTTPStatusError("x", request=request, response=httpx.Response(status))


@pytest.mark.parametrize(
    ("exc", "unreadable"),
    [
        (graph_ms.GraphPagingError("changed"), True),
        (_status_error(404, "https://graph.microsoft.com/v1.0/m"), True),
        (_status_error(500, "https://graph.microsoft.com/v1.0/m"), True),
        (_status_error(401, "https://graph.microsoft.com/v1.0/m"), False),
        (_status_error(429, "https://graph.microsoft.com/v1.0/m"), False),
        (_status_error(503, "https://graph.microsoft.com/v1.0/m"), False),
        (_status_error(400, "https://login.microsoftonline.com/t/token"), False),
        (httpx.ConnectError("offline"), False),
    ],
)
def test_only_an_item_refusal_counts_as_unreadable(exc, unreadable):
    """#1831: a sign-in or service outage must not mark mail unreadable."""
    assert graph_ms.item_unreadable(exc) is unreadable
