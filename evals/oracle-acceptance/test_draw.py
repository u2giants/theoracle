import json
import subprocess
import sys
from pathlib import Path

import pytest

from draw import draw

RECORDS = [
    {
        "family_id": f"f{i}",
        "groups": ["hard"] if i < 4 else ["easy"],
        "category": "a" if i % 2 else "b",
        "links": [f"order{i // 2}"],
    }
    for i in range(20)
]
SPEC = {"size": 6, "quotas": [["hard", 2]], "caps": {"a": 3, "b": 3}}


def test_replay_ignores_inventory_order():
    assert draw(RECORDS, SPEC, "s") == draw(list(reversed(RECORDS)), SPEC, "s")


def test_seed_changes_selection_and_commitment():
    one, two = draw(RECORDS, SPEC, "s"), draw(RECORDS, SPEC, "t")
    assert one["selected"] != two["selected"] and one["seed_commitment"] != two["seed_commitment"]


def test_quota_caps_and_no_shared_order():
    chosen = draw(RECORDS, SPEC, "s")["selected"]
    assert sum(int(f[1:]) < 4 for f in chosen) >= 2
    assert len({int(f[1:]) // 2 for f in chosen}) == len(chosen) == 6
    assert sum(int(f[1:]) % 2 for f in chosen) == 3


def test_shortfall_is_reported_not_shrunk():
    result = draw(RECORDS, {"size": 6, "quotas": [["hard", 3]]}, "s")
    assert result["shortfalls"] == {"hard": 1}  # f0/f1 and f2/f3 share orders


def test_exclusion_recorded_and_duplicate_rejected():
    records = [{**RECORDS[0], "excluded": "rehearsal product"}, *RECORDS[1:]]
    result = draw(records, SPEC, "s")
    assert result["excluded"] == [["f0", "rehearsal product"]] and "f0" not in result["selected"]
    with pytest.raises(ValueError):
        draw([RECORDS[0], RECORDS[0]], SPEC, "s")


def test_one_slot_can_fill_two_quotas():
    records = [
        {"family_id": "f0", "groups": ["first"]},
        {"family_id": "f1", "groups": ["first", "second"]},
        {"family_id": "f2", "groups": ["second"]},
    ]
    result = draw(records, {"size": 1, "quotas": [["first", 1], ["second", 1]]}, "s")
    assert result["selected"] == ["f1"]
    assert result["shortfalls"] == {}


def test_cli_carries_forward_prior_partition_locks(tmp_path):
    inventory = tmp_path / "inventory.jsonl"
    spec = tmp_path / "spec.json"
    seed = tmp_path / "seed.txt"
    seed.write_text("s", encoding="utf-8")
    command = [sys.executable, str(Path(__file__).with_name("draw.py")), inventory, spec, seed]

    def run_partition(rows, wanted):
        inventory.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        spec.write_text(json.dumps(wanted), encoding="utf-8")
        return json.loads(subprocess.check_output(command))

    pilot = run_partition([{"family_id": "pilot", "links": ["order1"]}], {"size": 1})
    unseen = run_partition(
        [
            {"family_id": "overlap", "links": ["order1"]},
            {"family_id": "unseen", "links": ["order2"]},
        ],
        {"size": 1, "locked_links": pilot["locked_links"]},
    )
    assert unseen["selected"] == ["unseen"]
    assert unseen["locked_links"] == ["order1", "order2"]
