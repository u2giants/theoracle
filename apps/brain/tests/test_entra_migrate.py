"""Cutover must preserve existing bindings and refuse incomplete conversions."""

from unittest import TestCase
from unittest.mock import MagicMock
from uuid import uuid4

from brain.entra_migrate import migrate_identities


class TestEntraMigration(TestCase):
    def test_converts_subject_and_fallback_once(self) -> None:
        users = [uuid4(), uuid4(), uuid4()]
        oids = [uuid4(), uuid4(), uuid4()]
        export = [[str(user), str(oid)] for user, oid in zip(users, oids, strict=True)]
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [
            (users[0], "opaque-sub"), (users[1], str(users[1])), (users[2], str(oids[2])),
        ]
        self.assertEqual(migrate_identities(conn, export), 2)
        updates = [c for c in conn.execute.call_args_list if c.args[0].startswith("UPDATE")]
        self.assertEqual([c.args[1] for c in updates], [(str(oids[i]), users[i]) for i in range(2)])
        conn.execute.return_value.fetchall.return_value = [(u, str(o)) for u, o in zip(users, oids, strict=True)]
        self.assertEqual(migrate_identities(conn, export), 0)

    def test_refuses_missing_duplicate_or_conflicting_bindings_before_writes(self) -> None:
        a, b, oid = uuid4(), uuid4(), uuid4()
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [(a, "legacy"), (b, str(oid))]
        first = [str(a), str(uuid4())]
        for export in ([first], [first, first], [first, [str(b), first[1]]],
                       [first, [str(b), str(uuid4())]]):
            with self.assertRaises(ValueError):
                migrate_identities(conn, export)
        self.assertFalse(any(c.args[0].startswith("UPDATE") for c in conn.execute.call_args_list))
