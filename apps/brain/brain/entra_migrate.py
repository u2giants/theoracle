"""Prebind Microsoft identities before switching AUTH_PROVIDER to entra.

Run python -m brain.entra_migrate against the migrated directory, feeding
headerless CSV (Supabase auth_user_id, Microsoft oid) on stdin. Use a verified
tenant identity export matched to the old provider accounts, never email alone.
All Microsoft accounts must be accounted for. No login or access flags change.
"""

import csv
import sys
from collections.abc import Iterable
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from psycopg import Connection


def migrate_identities(conn: "Connection", records: Iterable[list[str]]) -> int:
    bindings: dict[UUID, UUID] = {}
    for user, oid in records:
        user_id = UUID(user)
        if user_id in bindings:
            raise ValueError("Duplicate Supabase user")
        bindings[user_id] = UUID(oid)
    if not bindings or len(set(bindings.values())) != len(bindings):
        raise ValueError("Expected a nonempty, one-to-one Microsoft identity export")

    with conn.transaction():
        conn.execute("LOCK TABLE public.employee_identities IN SHARE ROW EXCLUSIVE MODE")
        rows = conn.execute(
            "SELECT auth_user_id, auth_provider_subject FROM public.employee_identities "
            "WHERE auth_provider = 'microsoft'"
        ).fetchall()
        if {user for user, _ in rows} != bindings.keys():
            raise ValueError("Export does not match the Microsoft directory")
        changes = []
        for user, subject in rows:
            oid = bindings[user]
            if subject == str(oid):
                continue
            # A UUID other than the old Supabase fallback may already be a binding.
            if subject and subject != str(user):
                try:
                    previous = UUID(subject)
                except ValueError:
                    pass  # Legacy opaque Microsoft sub.
                else:
                    if previous != oid:
                        raise ValueError("Refusing to replace an existing Microsoft object ID")
            changes.append((str(oid), user))
        for change in changes:
            conn.execute(
                "UPDATE public.employee_identities SET auth_provider_subject = %s "
                "WHERE auth_provider = 'microsoft' AND auth_user_id = %s",
                change,
            )
        return len(changes)


if __name__ == "__main__":
    from brain.db import get_pool

    with get_pool().connection() as connection:
        count = migrate_identities(connection, csv.reader(sys.stdin))
    print(f"Converted {count} Microsoft identities")
