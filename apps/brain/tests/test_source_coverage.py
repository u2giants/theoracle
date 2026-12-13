import json
from datetime import UTC, datetime

import httpx
import pytest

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
            {
                "id": "secret-1",
                "parentFolderId": "inbox",
                "hasAttachments": True,
                "receivedDateTime": NEW,
            },
            {"id": "secret-2", "parentFolderId": "junkemail"},
            {"id": "secret-3", "isDraft": True},
        ],
        "/users/a@pop.com/chats": [{"id": "chat"}],
        "/users/b@pop.com/chats": [{"id": "chat"}],
        "/users/a@pop.com/joinedTeams": [{"id": "team"}],
        "/users/b@pop.com/joinedTeams": [],
        "/teams/team/channels": [{"id": "channel"}],
        "/teams/team/channels/channel/messages": [
            {
                **_msg("root", OLD),
                "replies": [_msg("reply")],
                "replies@odata.nextLink": f"{cov.GRAPH}/reply-page",
            }
        ],
        "/reply-page": [_msg("reply"), _msg("reply2")],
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
    assert r["channels"] == 1 and r["channel_messages"] == 2
    assert r["errors"] == {"mail:http_403": 1} and r["complete"] is False
    hour = {"2026-09-30 19": 1}  # midnight UTC is the evening before in New York
    assert r["hourly_est"] == {
        "mail": hour,
        "chat": hour,
        "chat_app": {},
        "channel": {"2026-09-30 19": 2},
    }
    assert "pop.com" not in json.dumps(r) and "secret" not in json.dumps(r)


def test_out_of_time_is_reported_as_unfinished():
    requests = []

    def respond(request):
        requests.append(request.url.path)
        return _respond(request)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        r = cov.count_sources(
            client, ["a@pop.com", "b@pop.com"], SINCE, lambda: bool(requests)
        )
    assert requests == ["/v1.0/users/a@pop.com/mailFolders/junkemail"]
    assert r["unfinished"]["mailboxes"] == 2 and r["complete"] is False


def test_clickup_counts_tasks_by_new_york_hour():
    ms = str(int(datetime(2026, 12, 12, 15, tzinfo=UTC).timestamp() * 1000))

    def respond(request):
        if request.url.path.endswith("/team"):
            return httpx.Response(200, json={"teams": [{"id": "1"}]})
        assert request.url.params["date_updated_gt"]
        task = {"id": "secret-task", "date_created": ms, "date_updated": ms}
        return httpx.Response(200, json={"tasks": [task], "last_page": True})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        r = cov.count_clickup(client, SINCE, lambda: False)
    assert r["complete"] and r["tasks"] == 1
    assert r["last_updated_hourly_est"] == {"2026-12-12 10": 1}
    assert "secret" not in json.dumps(r)


def test_chats_only_resumes_and_counts_apps_apart():
    def respond(request):
        path = request.url.path.removeprefix("/v1.0")
        if path == "/users/a@pop.com/chats":
            return httpx.Response(200, json={"value": [{"id": "c1"}, {"id": "c2"}]})
        assert path.startswith("/chats/"), path
        assert request.url.params["$orderby"] == "createdDateTime desc"
        bot = {**_msg("bot"), "from": {"application": {"id": "x"}}}
        return httpx.Response(200, json={"value": [_msg("m"), bot]})

    def run(**kw):
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            return cov.count_sources(
                client, ["a@pop.com"], SINCE, lambda: False, chats_only=True, **kw
            )

    whole = run()
    assert whole["chats_finished"] == 2 and whole["complete"]
    assert whole["chat_messages"] == 2 and whole["chat_app_messages"] == 2
    first_mark = min(cov._digest(["c1"]), cov._digest(["c2"]))
    rest = run(chat_after=first_mark)
    assert rest["chats_finished"] == 1 and rest["chat_messages"] == 1


@pytest.mark.parametrize("failure", ["chat_list", "chat_messages"])
def test_chat_read_errors_stop_checkpoint_progress(failure):
    first, second, third = sorted(("c1", "c2", "c3"), key=lambda c: cov._digest([c]))
    requested_chats = []

    def respond(request):
        path = request.url.path.removeprefix("/v1.0")
        if path == "/failed-page":
            return httpx.Response(403)
        if path == "/users/a@pop.com/chats":
            body = {"value": [{"id": c} for c in (first, second, third)]}
            if failure == "chat_list":
                body["@odata.nextLink"] = f"{cov.GRAPH}/failed-page"
        else:
            chat = path.split("/")[2]
            requested_chats.append(chat)
            body = {"value": [_msg("m")]}
            if chat == second:
                body["@odata.nextLink"] = f"{cov.GRAPH}/failed-page"
        return httpx.Response(200, json=body)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = cov.count_sources(
            client, ["a@pop.com"], SINCE, lambda: False, chats_only=True
        )

    assert result["errors"] == {f"{failure}:http_403": 1}
    assert not result["complete"]
    if failure == "chat_list":
        assert requested_chats == []
        assert result["chats_finished"] == result["chat_messages"] == 0
        assert result["chat_resume_after"] is None
    else:
        assert requested_chats == [first, second]
        assert result["chats_finished"] == result["chat_messages"] == 1
        assert result["chat_resume_after"] == cov._digest([first])
