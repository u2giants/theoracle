"""#768 Step 3.4 gate: the offline Splink report is isolated and expires.

Synthetic data only; no Splink import (it lives in a separate offline env).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "eval" / "process_tools" / "splink_compare"
sys.path.insert(0, str(TOOL))
from report import (  # noqa: E402
    Party,
    build_report,
    deterministic_pairs,
    drop_withdrawn,
    is_expired,
    score_pairs,
    write_private,
)


def _parties() -> list[Party]:
    return [
        Party(
            "v1",
            "Vendor",
            "Acme Trading Co",
            domain="acme.cn",
            evidence_ids=frozenset({"e1"}),
        ),
        Party(
            "v2",
            "Vendor",
            "ACME Trading",
            domain="acme.cn",
            evidence_ids=frozenset({"e2"}),
        ),
        # Same name, nothing independent: never a candidate.
        Party("v3", "Vendor", "Acme Trading", evidence_ids=frozenset({"e3"})),
        # Shared domain but conflicting trusted IDs: vetoed.
        Party(
            "v4",
            "Vendor",
            "Bolt Ltd",
            trusted_id="T1",
            domain="bolt.com",
            evidence_ids=frozenset({"e4"}),
        ),
        Party(
            "v5",
            "Vendor",
            "Bolt Limited",
            trusted_id="T2",
            domain="bolt.com",
            evidence_ids=frozenset({"e5"}),
        ),
        # Different party type: blocked.
        Party(
            "c1",
            "Customer",
            "Acme Trading",
            domain="acme.cn",
            evidence_ids=frozenset({"e6"}),
        ),
        # Already settled by alias: excluded.
        Party(
            "v6",
            "Vendor",
            "Kite",
            aliases=frozenset({"kite co"}),
            domain="kite.io",
            evidence_ids=frozenset({"e7"}),
        ),
        Party(
            "v7", "Vendor", "Kite Co", domain="kite.io", evidence_ids=frozenset({"e8"})
        ),
    ]


def test_splink_candidate_isolation_and_expiry(tmp_path: Path) -> None:
    parties = _parties()
    scored = [
        ("v1", "v2", 0.99),
        ("v1", "v3", 0.99),
        ("v4", "v5", 0.99),
        ("v1", "c1", 0.99),
        ("v6", "v7", 0.99),
    ]
    report = build_report(parties, scored, graph_version=7, model_version="m1")
    assert [c["pair"] for c in report["candidates"]] == [["v1", "v2"]]
    assert report["proposal_only"] is True
    assert report["candidates"][0]["reasons"] == ["name", "domain"]
    assert report["candidates"][0]["evidence_ids"] == ["e1", "e2"]
    assert len(report["snapshot_digest"]) == 64

    # Expiry: graph-version change or retraction of any evidence.
    assert not is_expired(report, graph_version=7, retracted=set())
    assert is_expired(report, graph_version=8, retracted=set())
    assert is_expired(report, graph_version=7, retracted={"e2"})

    # Rerun excludes withdrawn evidence: the pair disappears.
    rerun = build_report(
        drop_withdrawn(parties, {"e2"}), scored, graph_version=7, model_version="m1"
    )
    assert rerun["candidates"] == []
    assert rerun["snapshot_digest"] != report["snapshot_digest"]

    # Private only: refused inside the repository, allowed outside it.
    with pytest.raises(ValueError):
        write_private(report, TOOL / "report.json")
    assert write_private(report, tmp_path / "r.json").exists()

    # Scoring against labels, and the deterministic comparator baseline.
    assert deterministic_pairs(parties) == {("v1", "v2"), ("v6", "v7")}
    labels = {("v1", "v2"): True, ("v1", "v3"): False}
    assert score_pairs({("v1", "v2")}, labels) == {
        "precision": 1.0,
        "recall": 1.0,
        "missed": 0,
        "false_merges": 0,
    }

    # Never on the live path: no brain module imports the offline tool.
    brain = Path(__file__).resolve().parents[1] / "brain"
    for path in brain.rglob("*.py"):
        text = path.read_text()
        assert "splink" not in text.lower(), path


def test_alias_and_name_reasons_require_matching_values() -> None:
    parties = [
        Party("a", "Vendor", "Acme", aliases=frozenset({"Other"}), domain="a.com"),
        Party("b", "Vendor", "Acme Ltd", domain="a.com"),
        Party("c", "Vendor", "Third", domain="a.com"),
    ]
    report = build_report(
        parties, [("a", "b", 1), ("a", "c", 1)], graph_version=1, model_version="m1"
    )
    assert [(c["pair"], c["reasons"]) for c in report["candidates"]] == [
        (["a", "b"], ["name", "domain"]),
        (["a", "c"], ["domain"]),
    ]
