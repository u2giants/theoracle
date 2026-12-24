"""ClickUp history projection through the authenticated application and local Postgres."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from psycopg.types.json import Jsonb

from brain.config import get_settings
from brain.intake.clickup_path import activity_events, insert_events, webhook_events
from brain.intake.clickup_projection import (
    Catalog,
    canonical_events,
    make_projection,
    project_batch,
)
from brain.intake.retract import retract_intake_item, retract_or_delete_source_data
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


def test_creation_webhook_fields_collapse_to_one_creation():
    rows = webhook_events({
        "event": "taskCreated",
        "task_id": TASK,
        "history_items": [
            item(field, 0, id=field) for field in ("status", "list", "assignee", "parent")
        ],
    })
    selected, _ = canonical_events(list(rows), context())
    assert [event["field"] for event in selected] == ["created"]


def test_malformed_status_values_leave_stage_unmapped():
    items = [
        item("status", minute, after={"status": value})
        for minute, value in enumerate((42, True, ["working"], {"name": "working"}), 1)
    ]
    events, _, counts = make_projection(
        list(activity_events(TASK, items)), context(), Catalog(), True
    )
    assert counts["unmapped_stages"] == 4
    assert all(e["attributes"]["stage"] is None for e in events)


def test_status_names_map_to_journey_stages_on_product_lists_only():
    from brain.intake.clickup_projection import journey_stage

    assert journey_stage("concp subm", "Licensing Management") == "Licensing approval"
    assert journey_stage("  Smpl  Sent Lic ", None) == "Sampling"
    assert journey_stage("dsn in work", None) == "Design"
    assert journey_stage("with buyer for approval", "Edge Generic") == "Customer"
    assert journey_stage("prod apprv", "Customer Refresh") == "Production"
    # Generic names and non-product lists never claim a journey stage.
    assert journey_stage("complete", "Edge Generic") is None
    assert journey_stage("in progress", None) is None
    assert journey_stage("concp subm", "Sprint 1") is None
    items = [item("created", 0), item("status", 5, "idea", "concp subm")]
    events, _, counts = make_projection(
        list(activity_events(TASK, items)), context(), Catalog(), True
    )
    status = next(e for e in events if e["attributes"]["field"] == "status")
    assert status["activity"] == "Licensing approval: concp subm"
    assert status["attributes"]["journey_stage"] == "Licensing approval"
    assert counts["journey_stages"] == 1


def test_forgetting_before_projection_suppresses_capture(db):
    for task in ("header-only", "whole-thread"):
        db.execute(
            "INSERT INTO cmap.clickup_process_capture (task_id, context) VALUES (%s, %s)",
            (task, Jsonb(context())),
        )
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, raw) "
        "VALUES ('clickup', 'task:header-only:header', 'header-only', '{}')"
    )
    assert retract_intake_item(db, "clickup", "task:header-only:header")
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, external_ref) "
        "VALUES ('text', 'Thread', '', %s, 0, 'clickup', 'whole-thread') RETURNING id",
        ("a" * 64,),
    ).fetchone()[0]
    retract_or_delete_source_data(db, [str(source_id)], hard_delete=True)
    assert db.execute(
        "SELECT task_id FROM cmap.clickup_process_capture WHERE suppressed ORDER BY task_id"
    ).fetchall() == [("header-only",), ("whole-thread",)]


def test_unverified_workspace_does_not_assign_or_count_header_accounts():
    catalog = Catalog(verified_workspaces={"another-workspace"})
    catalog.people["demo-workspace", "1001"] = ("actor", "role", None)
    raw = {**context(), "creator": {"id": 1001}}
    rows = list(
        activity_events(
            TASK,
            [item("created", 0), item("status", 1, "open", "done", actor_ref="1001")],
        )
    )
    records, _, counts = make_projection(rows, raw, catalog, True)
    assert len(records) == 2
    assert all(row["actor_person_entity_id"] is None for row in records)
    assert all(row["actor_role_entity_id"] is None for row in records)
    assert counts["mapped_actors"] == counts["mapped_creator_actors"] == 0
    assert counts["unmapped_actors"] == 1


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
                    actor_ref="1001",
                    id="stable",
                ),
                item("assignee", 20, after="recipient", actor_ref="1001"),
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
    catalog = Catalog(
        stages={("demo-list", "working"): "Active"},
        verified_workspaces={"demo-workspace"},
    )
    catalog.people["demo-workspace", "1001"] = (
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


def test_known_role_applies_to_earlier_steps_until_it_changes():
    rows = list(
        activity_events(
            TASK,
            [item("status", minute, "waiting", "working", actor_ref="1001") for minute in (1, 3)],
        )
    )
    for changed_at, expected in (
        (None, ["role", "role"]),
        (BASE + timedelta(minutes=2), [None, "role"]),
    ):
        catalog = Catalog(verified_workspaces={"demo-workspace"})
        catalog.people["demo-workspace", "1001"] = ("actor", "role", changed_at)
        events, _, _ = make_projection(rows, context(), catalog, True)
        activity = [e for e in events if e["attributes"]["source_kind"] == "activity"]
        assert [e["actor_person_entity_id"] for e in activity] == ["actor", "actor"]
        assert [e["actor_role_entity_id"] for e in activity] == expected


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
    # A surviving child's event references this task as its observed parent.
    db.execute(
        "INSERT INTO cmap.process_event_object (event_id, object_type, scope_key, object_key, qualifier) "
        "SELECT event_id, 'task', %s, %s, 'observed_parent' FROM cmap.process_event_object "
        "WHERE qualifier = 'subject' AND object_key = 'incomplete' LIMIT 1",
        (SCOPE, TASK),
    )
    assert retract_intake_item(db, "clickup", f"task:{TASK}:header")
    assert db.execute(
        "SELECT count(*) FROM cmap.process_event_object WHERE qualifier = 'observed_parent' AND object_key = %s",
        (TASK,),
    ).fetchone()[0] == 1
    assert db.execute(
        "SELECT count(*) FROM cmap.process_coverage WHERE object_key = %s", (TASK,)
    ).fetchone()[0] == 0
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


def test_rendered_actor_labels_require_unique_verified_workspace_accounts(db):
    from brain.intake.clickup_projection import _load_identities

    person_id = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) "
        "VALUES ('Person', 'Resolved Canonical Person') RETURNING id::text"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, source) "
        "VALUES (%s, 'Person', 'test admin', 'directory')",
        (person_id,),
    )
    catalog = Catalog(verified_workspaces={"demo-workspace"})
    _load_identities(
        db,
        [
            {
                "id": "demo-workspace",
                "members": [
                    {
                        "user": {
                            "id": 1001,
                            "username": "Staff Example",
                            "email": "ADMIN@test.invalid",
                            "displayName": "Shared Example",
                        }
                    },
                    {"user": {"id": 1002, "username": "Shared Example"}},
                    {
                        "user": {
                            "id": 1003,
                            "username": "Other Example",
                            "email": "nobody@test.invalid",
                        }
                    },
                ],
            }
        ],
        catalog,
    )
    rows = list(
        activity_events(
            TASK,
            [
                item("status", 1, "waiting", "review", actor_ref=" staff EXAMPLE "),
                item("status", 2, "review", "working", actor_ref="Shared Example"),
                item("status", 3, "working", "done", actor_ref="Other Example"),
                item("assignee", 4, after="Staff Example", actor_ref="Staff"),
            ],
        )
    )
    events, _, counts = make_projection(rows, context(), catalog, True)
    assert [
        e["actor_person_entity_id"]
        for e in events
        if e["attributes"]["source_kind"] == "activity"
    ] == [person_id, None, None, None]
    assert counts["mapped_actors"] == 1
    assert counts["unmapped_actors"] == 3


def test_snapshot_publishes_only_complete_ordered_transitions(
    client, admin_headers, db, monkeypatch
):
    from brain.intake import clickup_projection

    monkeypatch.setattr(get_settings(), "clickup_api_token", None)
    monkeypatch.setattr(clickup_projection, "_catalog_cache", None)
    tasks = []
    for index in range(32):
        task_id = f"snapshot-demo-{index}"
        minute = index * 1440
        details = {
            **context(),
            "date_created": item("created", minute)["date"],
            "date_updated": item("status", minute + 60)["date"],
            "parent": None,
        }
        tasks.append({"task_id": task_id, "complete": index < 31, "context": details})
        changes = [
            item("created", minute),
            item("status", minute + 60, "waiting", "working"),
        ]
        if index == 30:
            changes.append(item("status", minute + 60, "working", "closed"))
        insert_events(db, activity_events(task_id, changes))
    db.commit()
    assert (
        client.post(
            "/intake/clickup/process-capture",
            headers=admin_headers,
            json={"tasks": tasks},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/intake/clickup/process-project", headers=admin_headers, json={}
        ).status_code
        == 200
    )
    snapshot = client.post(
        "/intake/clickup/process-snapshots", headers=admin_headers, json={}
    )
    assert snapshot.status_code == 200
    assert snapshot.json()["counts"] == {
        "legacy_only_tasks": 0,
        "slices": 1,
        "qualified_slices": 1,
        "qualifying_cases": 30,
        "excluded_cases": 2,
    }
    (edge,) = db.execute(
        "SELECT dfg_edges FROM cmap.process_reality_snapshot WHERE invalidated_at IS NULL"
    ).fetchone()[0]
    assert {name: edge[name] for name in ("from", "to", "cases", "median_hours")} == {
        "from": "Task created",
        "to": "Stage: Active",
        "cases": 30,
        "median_hours": 1.0,
    }


def test_sku_attachment_requires_active_dated_evidence(
    client, admin_headers, db, monkeypatch
):
    from brain.extract.events import add_object_link
    from brain.intake import clickup_projection
    from brain.intake.retract import retract_or_delete_source_data

    monkeypatch.setattr(get_settings(), "clickup_api_token", None)
    monkeypatch.setattr(clickup_projection, "_catalog_cache", None)
    task = "verified-product-task"
    quote = f"{task} is the task for SKU-EXAMPLE."
    sources = []
    for digest in ("demo-product-evidence-a", "demo-product-evidence-b"):
        source = db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
            "VALUES ('text', 'Evidence', 'test/evidence', %s, 1) RETURNING id::text",
            (digest,),
        ).fetchone()[0]
        chunk = db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, 0, '{}', %s, 10) RETURNING id::text",
            (source, quote),
        ).fetchone()[0]
        assert add_object_link(
            db,
            scope=SCOPE,
            from_type="task",
            from_key=task,
            from_raw=task,
            to_type="sku",
            to_key="SKU-EXAMPLE",
            to_raw="SKU-EXAMPLE",
            qualifier="verified_product",
            source_row_key="verified-1",
            source_id=source,
            chunk_id=chunk,
            quote=quote,
            valid_from=BASE + timedelta(minutes=10),
        )
        sources.append(source)
    insert_events(
        db,
        activity_events(
            task,
            [
                item("created", 0),
                item("status", 20, "waiting", "working"),
            ],
        ),
    )
    db.commit()
    client.post(
        "/intake/clickup/process-capture",
        headers=admin_headers,
        json={"tasks": [{"task_id": task, "complete": True, "context": context()}]},
    )
    result = client.post(
        "/intake/clickup/process-project", headers=admin_headers, json={}
    )
    assert result.status_code == 200

    def attached():
        return db.execute(
            "SELECT e.activity FROM cmap.process_event_object eo "
            "JOIN cmap.process_event e ON e.id = eo.event_id "
            "WHERE eo.qualifier = 'product'"
        ).fetchall()

    assert attached() == [("Stage: Active",)]
    retract_or_delete_source_data(db, [sources[0]])
    assert attached() == [("Stage: Active",)]
    retract_or_delete_source_data(db, [sources[1]])
    assert attached() == []


def test_pim_identity_routes_and_cross_scope_provenance(
    client, admin_headers, db, monkeypatch
):
    from brain.extract.events import export_ocel
    from brain.intake import clickup_projection
    from brain.intake.clickup_products import PIM_SCOPE, QUALIFIER
    from brain.intake.retract import retract_or_delete_source_data

    monkeypatch.setattr(get_settings(), "clickup_api_token", None)
    monkeypatch.setattr(clickup_projection, "_catalog_cache", None)
    task = "pim-identity-demo"
    product = str(uuid4())
    observed = (BASE + timedelta(days=40)).isoformat()
    data = {
        "observed_at": observed,
        "links": [
            {"task_id": task, "product_id": product, "product_code": "PIM-EXAMPLE"},
            {
                "task_id": "no-projected-subject",
                "product_id": "00000000-0000-4000-8000-000000000802",
            },
        ],
    }
    insert_events(
        db,
        activity_events(
            task,
            [
                item("created", 0),
                item("status", 20, "waiting", "working"),
            ],
        ),
    )
    db.commit()
    assert (
        client.post(
            "/intake/clickup/process-capture",
            headers=admin_headers,
            json={"tasks": [{"task_id": task, "complete": True, "context": context()}]},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/intake/clickup/process-project", headers=admin_headers, json={}
        ).status_code
        == 200
    )
    upload = "/intake/clickup/product-links"
    query = f"/process-reality/task-products?task_id={task}"
    assert client.post(upload, json=data).status_code in {401, 403}
    assert client.get(query).status_code in {401, 403}
    response = client.post(upload, headers=admin_headers, json=data)
    assert response.status_code == 200
    assert response.json() == {
        "accepted": 1,
        "unchanged": 0,
        "missing_subject": 1,
        "suppressed": 0,
        "ambiguous": 0,
        "conflicting": 0,
    }
    assert (
        client.post(upload, headers=admin_headers, json=data).json()["unchanged"] == 1
    )
    assert client.get(query, headers=admin_headers).json() == {
        "products": [
            {
                "product_id": product,
                "product_code": "PIM-EXAMPLE",
                "observed_at": observed,
                "sku": None,
            }
        ]
    }
    row = db.execute(
        "SELECT l.from_scope, l.to_scope, l.to_type, l.to_key, l.quote, c.text, l.source_id::text "
        "FROM cmap.process_object_link l JOIN cmap.chunk c ON c.id = l.chunk_id "
        "WHERE l.qualifier = %s",
        (QUALIFIER,),
    ).fetchone()
    assert row[:4] == (SCOPE, PIM_SCOPE, "other", f"product:{product}")
    assert row[4] == row[5]
    assert task in row[4] and product in row[4] and "PIM-EXAMPLE" in row[4]
    export = export_ocel(db, SCOPE)
    (task_object,) = [
        obj for obj in export["objects"] if obj["id"].endswith(f"|task|{task}")
    ]
    (identity,) = [
        rel for rel in task_object["relationships"] if rel["qualifier"] == QUALIFIER
    ]
    assert identity["objectId"] == f"{PIM_SCOPE}|other|product:{product}"
    assert all(
        all(rel["objectId"] != identity["objectId"] for rel in event["relationships"])
        for event in export["events"]
    )
    replacement = {
        "observed_at": observed,
        "links": [{"task_id": task, "product_id": str(uuid4())}],
    }
    assert (
        client.post(upload, headers=admin_headers, json=replacement).json()[
            "conflicting"
        ]
        == 1
    )
    assert (
        client.post(
            upload,
            headers=admin_headers,
            json={**replacement, "observed_at": "2300-01-01T00:00:00Z"},
        ).status_code
        == 422
    )
    retract_or_delete_source_data(db, [row[6]], hard_delete=True)
    db.commit()
    assert client.get(query, headers=admin_headers).json() == {"products": []}
    assert (
        client.post(upload, headers=admin_headers, json=data).json()["suppressed"] == 1
    )
    assert all(
        obj["id"] != identity["objectId"] for obj in export_ocel(db, SCOPE)["objects"]
    )
    assert (
        client.post(upload, headers=admin_headers, json=replacement).json()["accepted"]
        == 1
    )
    task_source = db.execute(
        "SELECT source_id::text FROM cmap.clickup_process_capture WHERE task_id = %s",
        (task,),
    ).fetchone()[0]
    retract_or_delete_source_data(db, [task_source])
    db.commit()
    assert client.get(query, headers=admin_headers).json() == {"products": []}
    assert (
        client.post(upload, headers=admin_headers, json=replacement).json()[
            "suppressed"
        ]
        == 1
    )
    assert not any(
        obj["id"].startswith(f"{PIM_SCOPE}|")
        for obj in export_ocel(db, SCOPE)["objects"]
    )


def test_verified_actor_aliases_allow_historical_accounts_without_guessing(db):
    from brain.intake.clickup_projection import _load_identities

    person, another = [
        db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name) "
            "VALUES ('Person', %s) RETURNING id::text",
            (label,),
        ).fetchone()[0]
        for label in ("Map Person", "Other Map Person")
    ]
    db.execute(
        "INSERT INTO public.employees (id, name, email, disabled_at) VALUES "
        "('00000000-0000-4000-8000-000000000811', 'Historical Example', 'verified@popcre.com', NULL), "
        "('00000000-0000-4000-8000-000000000812', 'Other Example', 'other@example.invalid', now()) "
        "ON CONFLICT (id) DO NOTHING"
    )
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, source) VALUES "
        "(%s, 'Person', 'historical example', 'directory'), "
        "(%s, 'Person', 'other example', 'directory')",
        (person, another),
    )
    db.execute(
        "INSERT INTO public.employee_identities (id, employee_id, auth_user_id, email) "
        "VALUES ('00000000-0000-4000-8000-000000000814', "
        "'00000000-0000-4000-8000-000000000811', "
        "'00000000-0000-4000-8000-000000000815', 'login@example.invalid') "
        "ON CONFLICT (id) DO NOTHING"
    )
    catalog = Catalog(verified_workspaces={"demo-workspace"})
    _load_identities(
        db,
        [],
        catalog,
        {
            "demo-workspace": [
                {"id": 1, "username": "Verified Former", "email": "verified@edgeho.me"},
                {
                    "id": 2,
                    "username": "Verified Former",
                    "email": "login@example.invalid",
                },
                {
                    "id": 3,
                    "username": "Shared Label (deactivated)",
                    "email": "other@example.invalid",
                },
                {"id": 4, "username": "Shared Label", "email": "verified@popcre.com"},
                {
                    "id": 5,
                    "username": "ClickBot Changed Status",
                    "email": "other@example.invalid",
                },
                {
                    "id": 6,
                    "username": "Collision Example",
                    "email": "verified@popcre.com",
                },
                {"id": 7, "username": "Collision Example"},
                {
                    "id": 8,
                    "username": "ExactHandle",
                    "displayName": "NameOnly",
                    "email": "verified@popcre.com",
                },
                {"id": 9, "username": "You", "email": "verified@popcre.com"},
            ]
        },
    )
    refs = [
        "Verified Former (deactivated)",
        "LOGIN@example.invalid",
        "2",
        "Shared Label (deactivated)",
        "Shared Label",
        "ClickBot Changed Status",
        "Collision Example",
        "Verified",
        "ExactHandle",
        "NameOnly",
        "You",
    ]
    rows = list(
        activity_events(
            TASK,
            [
                item("status", minute, "waiting", "working", actor_ref=ref)
                for minute, ref in enumerate(refs, start=1)
            ],
        )
    )
    events, _, counts = make_projection(rows, context(), catalog, True)
    assert [
        e["actor_person_entity_id"]
        for e in events
        if e["attributes"]["source_kind"] == "activity"
    ] == [person, person, person, another, None, None, None, None, person, None, None]
    assert counts["mapped_actors"] == 5
    assert counts["unmapped_actors"] == 6


def test_exact_legacy_address_wins_over_mailbox_name(db):
    from brain.intake.clickup_projection import _load_identities

    person = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) "
        "VALUES ('Person', 'Duplicate Example') RETURNING id::text"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO public.employees (id, name, email, disabled_at) VALUES "
        "('00000000-0000-4000-8000-000000000821', 'Duplicate Example', 'dupe@popcre.com', NULL), "
        "('00000000-0000-4000-8000-000000000822', 'Dupe Example', 'dupe@edgeho.me', now()) "
        "ON CONFLICT (id) DO NOTHING"
    )
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, source) "
        "VALUES (%s, 'Person', 'dupe example', 'directory')",
        (person,),
    )
    catalog = Catalog()
    _load_identities(
        db,
        [],
        catalog,
        {
            "demo-workspace": [
                {"id": 1, "username": "Duplicate Example", "email": "dupe@edgeho.me"}
            ]
        },
    )
    assert catalog.people["demo-workspace", "1"][0] == person


def test_actor_only_refresh_preserves_existing_process_evidence(
    client, admin_headers, db, monkeypatch
):
    from brain.intake import clickup_projection as projection

    task = "actor-refresh-example"
    person = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) "
        "VALUES ('Person', 'Map Person') RETURNING id::text"
    ).fetchone()[0]
    db.execute(
        "DELETE FROM cmap.intake_item WHERE origin = 'clickup' AND thread_key = %s",
        (task,),
    )
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, raw) VALUES "
        "('clickup', 'task:' || %s || ':header', %s, %s)",
        (
            task,
            task,
            Jsonb({**context(), "assignees": [{"id": 1001}]}),
        ),
    )
    insert_events(
        db,
        activity_events(
            task,
            [
                item("created", 0),
                item("status", 20, "waiting", "working", actor_ref="Independent Actor"),
            ],
        ),
    )
    db.commit()
    settings = get_settings()
    monkeypatch.setattr(settings, "clickup_api_token", None)
    monkeypatch.setattr(projection, "_catalog_cache", None)
    original_loader = projection.load_catalog
    catalog = Catalog()
    monkeypatch.setattr(projection, "load_catalog", lambda *_args, **_kwargs: catalog)
    cap = "/intake/clickup/process-capture"
    project = "/intake/clickup/process-project"
    assert (
        client.post(
            cap,
            headers=admin_headers,
            json={
                "tasks": [{"task_id": task, "complete": True, "context": context()}],
            },
        ).status_code
        == 200
    )
    assert client.post(project, headers=admin_headers, json={}).status_code == 200

    def evidence():
        return db.execute(
            "SELECT id, source_id, chunk_id, activity, occurred_at, attributes, quote "
            "FROM cmap.process_event ORDER BY external_event_key"
        ).fetchall()

    before = evidence()
    db.execute(
        "UPDATE cmap.process_event SET actor_person_entity_id = %s WHERE activity = 'Stage unknown'",
        (person,),
    )
    db.commit()
    refresh = {"actors_only": True, "limit": 200}
    monkeypatch.setattr(projection, "load_catalog", original_loader)
    assert client.post(project, headers=admin_headers, json=refresh).status_code == 503
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.process_event WHERE actor_person_entity_id IS NOT NULL"
        ).fetchone()[0]
        == 1
    )
    monkeypatch.setattr(projection, "load_catalog", lambda *_args, **_kwargs: catalog)
    catalog.verified_workspaces.add("demo-workspace")
    catalog.people["demo-workspace", "1001"] = (person, None, None)
    assert client.post(
        cap,
        headers=admin_headers,
        json={"tasks": [{"task_id": task, "context": {"creator": {"id": 1001}}}]},
    ).json() == {"changed": 1}
    complete, stored_context = db.execute(
        "SELECT complete, context FROM cmap.clickup_process_capture WHERE task_id = %s",
        (task,),
    ).fetchone()
    assert complete is True and stored_context["list"] == context()["list"]
    assert stored_context["date_created"] == str(context()["date_created"])
    result = client.post(project, headers=admin_headers, json=refresh)
    assert result.status_code == 200, result.text
    assert result.json()["counts"]["actor_fields_updated"] == 2
    assert result.json()["counts"]["mapped_creator_actors"] == 1
    assert result.json()["counts"]["unmapped_actors"] == 1
    assert evidence() == before
    assert db.execute(
        "SELECT activity, actor_person_entity_id::text FROM cmap.process_event ORDER BY occurred_at"
    ).fetchall() == [("Task created", person), ("Stage unknown", None)]
    assert (
        client.post(project, headers=admin_headers, json=refresh).json()["counts"][
            "actor_fields_updated"
        ]
        == 0
    )
    assert (
        client.post(
            project, headers=admin_headers, json={**refresh, "queue": True}
        ).status_code
        == 422
    )

    catalog = Catalog()
    assert client.post(project, headers=admin_headers, json={}).status_code == 200
    assert db.execute(
        "SELECT activity, actor_person_entity_id::text FROM cmap.process_event ORDER BY occurred_at"
    ).fetchall() == [("Task created", person), ("Stage unknown", None)]


def test_actor_refresh_creates_only_new_unambiguous_historical_directory_people(db):
    from brain.intake.clickup_projection import _employee_alias, _load_identities

    former_id, other_id = str(uuid4()), str(uuid4())
    db.execute(
        "INSERT INTO public.employees (id, name, email, disabled_at) VALUES "
        "(%s, 'Exact Former Example', 'exact-former@directory.invalid', now()), "
        "(%s, 'Unbacked Existing Example', 'other-former@directory.invalid', now())",
        (former_id, other_id),
    )
    db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) "
        "VALUES ('Person', 'Unbacked Existing Example')"
    )
    accounts = {
        "demo-workspace": [
            {
                "id": 1,
                "username": "Former Provider Example",
                "email": "exact-former@directory.invalid",
            },
            {
                "id": 2,
                "username": "Existing Provider Example",
                "email": "other-former@directory.invalid",
            },
        ]
    }
    catalog = Catalog()
    _load_identities(db, [], catalog, accounts, create_people=True)
    person, role, _ = catalog.people["demo-workspace", "1"]
    assert role is None
    assert ("demo-workspace", "2") not in catalog.people
    assert db.execute(
        "SELECT source FROM cmap.entity_alias WHERE entity_id = %s AND normalized_name = %s",
        (person, _employee_alias(former_id)),
    ).fetchone() == ("directory_employee_identity",)
    replay = Catalog()
    _load_identities(db, [], replay, accounts, create_people=True)
    assert replay.people["demo-workspace", "1"][0] == person
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.entity WHERE canonical_name = 'Exact Former Example'"
        ).fetchone()[0]
        == 1
    )


def test_creation_never_overrides_a_contradictory_explicit_actor():
    catalog = Catalog(verified_workspaces={"demo-workspace"})
    catalog.people["demo-workspace", "1001"] = ("verified-creator", None, None)
    catalog.people["demo-workspace", "1002"] = ("different-person", None, None)
    raw = {**context(), "creator": {"id": 1001}}
    for ref, person in (
        ("1001", "verified-creator"),
        ("You", "verified-creator"),
        ("1002", None),
        ("1003", None),
        ("Unresolved Label", None),
        ("ClickBot (automated)", None),
    ):
        rows = list(activity_events(TASK, [item("created", 0, actor_ref=ref)]))
        records, _, _ = make_projection(rows, raw, catalog, True)
        assert records[0]["actor_person_entity_id"] == person
    rows = list(activity_events(TASK, [item("created", 1, actor_ref="You")]))
    records, _, _ = make_projection(rows, raw, catalog, True)
    assert records[0]["actor_person_entity_id"] is None


def test_only_exact_attested_viewer_events_use_same_task_creation():
    catalog = Catalog(verified_workspaces={"demo-workspace"})
    catalog.people["demo-workspace", "1001"] = ("verified-creator", None, None)
    rows = list(
        activity_events(
            TASK,
            [
                item("created", 0, actor_ref="You"),
                item("status", 20, "open", "working", actor_ref="You"),
                item("status", 40, "working", "done", actor_ref="You"),
                item("status", 60, "working", "done", actor_ref="Different Person"),
            ],
        )
    )
    raw = {
        **context(),
        "creator": {"id": 1001},
        "viewer_event_keys": [
            rows[1]["event_key"],
            rows[3]["event_key"],
        ],
    }
    projected, _, _ = make_projection(rows, raw, catalog, True)
    assert [e["actor_person_entity_id"] for e in projected] == [
        "verified-creator",
        "verified-creator",
        None,
        None,
    ]
    projected, _, _ = make_projection(rows[1:], raw, catalog, True)
    assert all(
        e["actor_person_entity_id"] is None
        for e in projected
        if e["attributes"]["field"] != "created"
    )


def test_direct_email_fallback_loses_actor_after_last_verbatim_quote_is_withdrawn(db):
    from brain.extract.normalize import normalize_name
    from brain.intake.clickup_projection import _load_identities, _write_events
    from brain.intake.retract import retract_or_delete_source_data

    address = "explicit-evidence@example.invalid"
    person = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) "
        "VALUES ('Person', %s) RETURNING id::text",
        (address,),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, source) "
        "VALUES (%s, 'Person', %s, 'resolve')",
        (person, normalize_name(address, "Person")),
    )
    sources = []
    for key, evidence in (
        ("direct-proof-a", f"The full address was {address}."),
        ("direct-proof-b", f"Contact ({address}) about the task."),
        ("wrong-substring", f"Contact {address}.another.invalid instead."),
    ):
        source = db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
            "VALUES ('text','Demo','test/demo',%s,42) RETURNING id::text",
            (key,),
        ).fetchone()[0]
        chunk = db.execute(
            "INSERT INTO cmap.chunk (source_id,ordinal,locator,text,token_count) "
            "VALUES (%s,0,'{}',%s,12) RETURNING id::text",
            (source, evidence),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO cmap.mention (chunk_id,entity_type,surface_name,normalized_name,quote,entity_id) "
            "VALUES (%s,'Person',%s,%s,%s,%s)",
            (chunk, address, normalize_name(address, "Person"), evidence, person),
        )
        sources.append(source)
    catalog = Catalog(verified_workspaces={"demo-workspace"})
    _load_identities(
        db,
        [],
        catalog,
        {
            "demo-workspace": [
                {"id": 1001, "username": "Provider Handle", "email": address}
            ]
        },
    )
    raw = list(
        activity_events(TASK, [item("status", 20, "open", "working", actor_ref="1001")])
    )
    projected, _, _ = make_projection(raw, context(), catalog, True)
    _write_events(db, TASK, SCOPE, None, projected, context(), None)

    def status_actor():
        return db.execute(
            "SELECT actor_person_entity_id::text, actor_role_entity_id, attributes->>'actor_identity_source' "
            "FROM cmap.process_event WHERE attributes->>'field' = 'status'"
        ).fetchone()

    assert status_actor() == (person, None, "direct_email")
    retract_or_delete_source_data(db, [sources[0]])
    assert status_actor() == (person, None, "direct_email")
    retract_or_delete_source_data(db, [sources[1]])
    assert status_actor() == (None, None, None)


def test_shared_projection_header_carries_only_verified_actor_context():
    from brain.intake.clickup_projection import _projection_header

    raw = {**context(), "creator": {"id": "1001"}}
    portal = {
        **raw,
        "list": {"id": "other-list"},
        "date_updated": ms(BASE + timedelta(days=5)),
        "creator": {"id": "1001", "email": "creator@example.invalid"},
        "viewer_event_keys": ["activity:" + "a" * 64],
    }
    result = _projection_header(raw, portal)
    assert result["creator"] == portal["creator"]
    assert result["viewer_event_keys"] == portal["viewer_event_keys"]
    assert (
        result["list"] == raw["list"] and result["date_updated"] == raw["date_updated"]
    )
    for mismatch in (
        {"team_id": "other-workspace"},
        {"date_created": ms(BASE + timedelta(seconds=1))},
    ):
        assert _projection_header(raw, {**portal, **mismatch}) == raw
    contradictory = _projection_header(raw, {**portal, "creator": {"id": "1002"}})
    assert contradictory["creator"] is None
    assert "viewer_event_keys" not in contradictory


def test_without_prepared_restores_threshold_even_on_error() -> None:
    """#768 C3: the projection pipeline never uses server-side prepares."""
    from brain.intake.clickup_projection import _without_prepared

    class Conn:
        prepare_threshold = 5

    conn = Conn()
    with _without_prepared(conn):
        assert conn.prepare_threshold is None
    assert conn.prepare_threshold == 5
    try:
        with _without_prepared(conn):
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert conn.prepare_threshold == 5


def test_a_listed_page_projects_only_those_tasks(db):
    for task in ("listed", "other"):
        db.execute(
            "INSERT INTO cmap.clickup_process_capture (task_id, context) VALUES (%s, %s)",
            (task, Jsonb(context())),
        )
    db.commit()
    page = project_batch(get_settings(), None, 200, Catalog(), only=["listed"])
    assert page["counts"]["tasks"] == 1
