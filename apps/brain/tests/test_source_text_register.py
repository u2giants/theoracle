"""#2263: every table says how it forgets a document."""

from __future__ import annotations

import importlib
import inspect
from typing import Any

from brain.source_text import ENFORCED, KINDS, REGISTER

HOW = (
    "Add it to brain/source_text.py. If it holds text written from documents, also make "
    "sure that text stops being readable when one of them is withdrawn or restricted."
)


def _tables(db: Any) -> set[str]:
    return {
        r[0]
        for r in db.execute(
            "SELECT relname FROM pg_class WHERE relnamespace = 'cmap'::regnamespace "
            "AND relkind IN ('r', 'p') AND NOT relispartition"
        ).fetchall()
    }


def test_every_source_table_declares_how_it_is_forgotten(db: Any) -> None:
    tables = _tables(db)
    assert not tables - REGISTER.keys(), f"no rule for {sorted(tables - REGISTER.keys())}. {HOW}"
    gone = REGISTER.keys() - tables
    assert not gone, f"tables that no longer exist: {sorted(gone)}. Remove them from the register."
    db.execute("CREATE TABLE cmap.written_from_documents (body text, source_ids uuid[])")
    assert _tables(db) - REGISTER.keys() == {"written_from_documents"}
    db.rollback()


def test_a_table_that_follows_documents_is_not_called_free_of_them(db: Any) -> None:
    """A list of documents on a row means its text was written from them."""
    listed = {
        r[0]
        for r in db.execute(
            "SELECT table_name FROM information_schema.columns "
            "WHERE table_schema = 'cmap' AND column_name = 'source_ids'"
        ).fetchall()
    }
    free = {t for t in listed if REGISTER[t].kind in ("no_document_text", "written_by_a_person")}
    # Item numbers and delay stages; the ids only say what was read.
    assert free <= {"sample_delay"}


def test_each_rule_names_what_applies_it() -> None:
    for table, rule in REGISTER.items():
        assert rule.kind in KINDS and rule.reason, table
        if rule.kind not in ENFORCED:
            assert not rule.enforced_by, table
            continue
        module_name, name = rule.enforced_by.split(":")
        module = importlib.import_module(module_name)
        assert hasattr(module, name), rule.enforced_by
        if rule.kind == "on_withdrawal":
            assert f"cmap.{table}" in inspect.getsource(module), table
