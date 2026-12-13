import json
from datetime import UTC, datetime

import httpx

from brain.eval import source_coverage as cov

SINCE = datetime(2026, 9, 10, tzinfo=UTC)
NEW, OLD = "2026-10-01T00:00:00Z", "2026-01-01T00:00:00Z"


def _msg(i, when=NEW):
    return {"id": i, "messageType": "message", "createdDateTime": when}


def _respond(request):
    path = request.url.path.removeprefix("/v1.0")
    if path.startswith("/users/b@pop.com/mailFolders"):
        return httpx.Response(403)
    if "/mailFolders/" in path:
        return httpx.Response(200, json={"id": path.rsplit("/", 1)[-1]})
    bodies = {
        "/users/a@pop.com/messages": [
            {"id": "secret-1", "parentFolderId": "inbox", "hasAttachments": True},
            {"id": "secret-2", "parentFolderId": "junkemail"},
            {"id": "secret-3", "isDraft": True},
        ],
        "/users/a@pop.com/chats": [{"id": "chat"}],
        "/users/b@pop.com/chats": [{"id": "chat"}],
        "/users/a@pop.com/joinedTeams": [{"id": "team"}],
        "/users/b@pop.com/joinedTeams": [],
        "/teams/team/channels": [{"id": "channel"}],
        "/teams/team/channels/channel/messages": [
            {**_msg("root", OLD), "replies": [_msg("reply")]}
        ],
        "/chats/chat/messages": [_msg("m1"), _msg("m0", OLD)],
    }
    return httpx.Response(200, json={"value": bodies[path]})


def test_counts_every_surface_and_leaks_nothing():
    with httpx.Client(transport=httpx.MockTransport(_respond)) as client:
        r = cov.count_sources(client, ["a@pop.com", "b@pop.com"], SINCE, lambda: False)
    assert r["per_person_mail"] == [
        {"messages": 1, "with_attachments": 1},
        {"error": "http_403"},
    ]
    assert r["mail_unique"] == 1 and r["chats"] == 1 and r["chat_messages"] == 1
    assert r["channels"] == 1 and r["channel_messages"] == 1
    assert r["errors"] == {"mail:http_403": 1} and r["complete"] is False
    assert "pop.com" not in json.dumps(r) and "secret" not in json.dumps(r)


def test_out_of_time_is_reported_as_unfinished():
    with httpx.Client(transport=httpx.MockTransport(_respond)) as client:
        r = cov.count_sources(client, ["a@pop.com"], SINCE, lambda: True)
    assert r["unfinished"]["mailboxes"] == 1 and r["complete"] is False
