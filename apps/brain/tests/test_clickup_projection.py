"""ClickUp history projection through the authenticated application and local Postgres."""

from datetime import UTC, datetime, timedelta

from psycopg.types.json import Jsonb

from brain.config import get_settings
from brain.intake.clickup_path import activity_events, insert_events
from brain.intake.clickup_projection import Catalog, canonical_events, make_projection
from brain.intake.retract import retract_intake_item
from brain.process_mining import load_cases, qualify

BASE = datetime(2026, 1, 1, tzinfo=UTC)
TASK = "demo-task"
SCOPE = "clickup:team:demo-workspace"


def ms(at):
    return int(at.timestamp() * 1000)


def item(field, minute, before=None, after=None, **kwargs):
    return {
        "field": field,
        "date": ms(BASE + timedelta(minutes=minute)),
        "before": before,
        "after": after,
        **kwargs,
    }


def context():
    return {
        "team_id": "demo-workspace",
        "list": {"id": "demo-list", "name": "Test list"},
        "status": {"status": "working", "type": "custom"},
        "date_created": ms(BASE),
        "date_updated": ms(BASE + timedelta(minutes=20)),
        "parent": "demo-parent",
        "collected_at": (BASE + timedelta(days=1)).isoformat(),
    }


def test_explicit_identity_and_time_uncertainty():
    observed = list(
        activity_events(
            TASK,
            [
                item("created", 0),
                item(
                    "status",
                    20,
                    "waiting",
                    "working",
                    actor_ref="operator",
                    id="stable",
                ),
                item("assignee", 20, after="recipient", actor_ref="operator"),
            ],
        )
    )
    webhook = {
        **observed[1],
        "kind": "webhook",
        "event_key": "webhook:stable",
        "raw": {"item": {"id": "stable", "date": ms(BASE + timedelta(minutes=20))}},
    }
    unrelated = {
        **webhook,
        "event_key": "webhook:different",
        "raw": {"item": {"id": "different", "date": ms(BASE + timedelta(minutes=20))}},
    }
    receipt = {
        **webhook,
        "event_key": "webhook:receipt",
        "raw": {"item": {"id": "receipt"}},
        "at": BASE + timedelta(minutes=30),
    }
    selected, counts = canonical_events(
        [*observed, webhook, unrelated, receipt], context()
    )
    assert len(selected) == 4
    assert counts["matched_webhooks"] == counts["overlapping_webhook_support"] == 1
    assert counts["raw_receipt_time_webhooks"] == 1
    assert not any(
        row["external_event_key"] == "clickup:source:different" for row in selected
    )
    catalog = Catalog(stages={("demo-list", "working"): "Active"})
    catalog.people["demo-workspace", "operator"] = (
        "actor",
        "role",
        BASE + timedelta(minutes=1),
    )
    events, coverage, _ = make_projection(
        [*observed, receipt], context(), catalog, True
    )
    assigned = next(
        event for event in events if event["attributes"]["field"] == "assignee"
    )
    assert assigned["actor_person_entity_id"] == "actor"
    assert assigned["actor_role_entity_id"] == "role"
    assert assigned["attributes"]["original_after"] == "recipient"
    assert assigned["attributes"]["duration_excluded"]
    assert coverage["tied_timestamp_events"] == 2
    assert coverage["receipt_time_events"] == 1


def test_authenticated_projection_is_restartable_and_forgettable(
    client, admin_headers, db, monkeypatch
):
    db.execute(
        "DELETE FROM cmap.intake_item WHERE origin = 'clickup' AND thread_key = %s",
        (TASK,),
    )
    db.commit()
    settings = get_settings()
    monkeypatch.setattr(settings, "clickup_api_token", None)
    from brain.intake import clickup_projection

    monkeypatch.setattr(clickup_projection, "_catalog_cache", None)
    capture = "/intake/clickup/process-capture"
    projector = "/intake/clickup/process-project"
    tasks = {
        "tasks": [
            {"task_id": TASK, "complete": True, "context": context()},
            {"task_id": "incomplete", "complete": False},
            {"task_id": "no-evidence", "complete": False},
        ]
    }
    assert client.post(capture, json=tasks).status_code in {401, 403}
    assert client.post(capture, headers=admin_headers, json=tasks).json() == {
        "changed": 3
    }
    assert client.post(capture, headers=admin_headers, json=tasks).json() == {
        "changed": 0
    }
    for task_id in (TASK, "incomplete"):
        insert_events(
            db,
            activity_events(
                task_id,
                [
                    item("created", 0),
                    item("status", 20, "waiting", "working"),
                ],
            ),
        )
    db.commit()
    response = client.post(projector, headers=admin_headers, json={"limit": 1})
    assert response.status_code == 200, response.text
    assert response.json()["next_after"] == TASK
    response = client.post(
        projector, headers=admin_headers, json={"after": TASK, "limit": 200}
    )
    assert response.status_code == 200, response.text
    assert response.json()["counts"]["without_events"] == 1
    records = db.execute(
        "SELECT id, activity, actor_person_entity_id, attributes->>'list_id' "
        "FROM cmap.process_event ORDER BY external_event_key"
    ).fetchall()
    assert [r[1] for r in records[:2]] == ["Stage: Active", "Task created"]
    assert all(row[2] is None for row in records)
    assert all(row[3] == "demo-list" for row in records[:2])
    assert len(records) == 4
    assert db.execute(
        "SELECT qualifier, count(*) FROM cmap.process_object_link GROUP BY qualifier ORDER BY qualifier"
    ).fetchall() == [("observed_on_list", 2), ("snapshot_parent", 1)]
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.process_event_object WHERE qualifier = 'snapshot_parent'"
        ).fetchone()[0]
        == 0
    )
    cases, coverage = load_cases(db, "task", None)
    complete, excluded, _qualified = qualify(cases, coverage)
    assert complete == [(SCOPE, TASK)]
    assert excluded == 1

    response = client.post(projector, headers=admin_headers, json={})
    assert response.status_code == 200, response.text
    assert db.execute(
        "SELECT id FROM cmap.process_event ORDER BY external_event_key"
    ).fetchall() == [(row[0],) for row in records]
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, raw) "
        "VALUES ('clickup', 'task:' || %s || ':header', %s, %s)",
        (TASK, TASK, Jsonb(context())),
    )
    assert retract_intake_item(db, "clickup", f"task:{TASK}:header")
    db.commit()
    assert (
        client.post(projector, headers=admin_headers, json={}).json()["counts"][
            "suppressed_tasks"
        ]
        == 1
    )
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.process_event WHERE scope_key = %s AND retracted_at IS NULL",
            (SCOPE,),
        ).fetchone()[0]
        == 0
    )

    response = client.post(
        "/intake/clickup/process-snapshots", headers=admin_headers, json={}
    )
    assert response.status_code == 200, response.text
    assert response.json()["counts"]["excluded_cases"] == 1
