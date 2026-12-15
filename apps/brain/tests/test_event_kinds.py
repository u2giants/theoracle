"""Typed event kinds (#768 C1): real activity names, no records."""

from __future__ import annotations

import pytest

from brain.extract.event_kinds import event_kind


@pytest.mark.parametrize(
    ("activity", "kind"),
    [
        ("Licensing approval: concp apprv", "approval"),
        ("Licensing: Concept Approved", "approval"),
        ("Customer: buyer approv", "approval"),
        ("Customer: with buyer for approval", "unknown"),
        ("Internal: michele appr", "approval"),
        ("Licensing: Concept Needs Revisions", "rejection"),
        ("Licensing: Concept approved with Changes", "rejection"),
        ("Licensing approval: concp apprv comments", "rejection"),
        ("Assignee changed", "assignment"),
        ("Production: prod apprv", "production"),
        ("PO sent to factory", "production"),
        ("Left factory port (ETD)", "shipment"),
        ("Shipped to customer", "shipment"),
        ("Sampling: smpl recvd", "receipt"),
        ("Sampling: smpl recv", "receipt"),
        ("Sampling: smpl shipd", "shipment"),
        ("No exceptions", "unknown"),
        ("Not received", "unknown"),
        ("Not shipped", "unknown"),
        ("Shipped, no exceptions", "shipment"),
        ("Licensing: Pre-pro Photos Received", "receipt"),
        ("Internal approval with caveat, no exceptions", "exception"),
        ("Task created", "unknown"),
        ("Licensing approval: concp subm", "unknown"),
        ("", "unknown"),
        (None, "unknown"),
    ],
)
def test_event_kind(activity: str | None, kind: str) -> None:
    assert event_kind(activity) == kind
