"""Review-fixer cleanup stays attached to Brain CI's pull request and queue runs."""

from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"


def workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def test_stale_fix_retirement_is_advisory_and_uses_trusted_code() -> None:
    brain = workflow("brain-ci.yml")
    events = brain.get("on", brain.get(True))
    assert events == {"pull_request": None, "merge_group": None}
    jobs = brain["jobs"]
    cleanup = jobs["stale-fixes"]
    assert "needs" not in cleanup
    assert all("stale-fixes" not in job.get("needs", []) for job in jobs.values())
    assert cleanup["continue-on-error"] is True
    assert " ".join(cleanup["if"].split()) == (
        "github.event_name == 'merge_group' || "
        "(github.event_name == 'pull_request' &&"
        " github.event.pull_request.head.repo.full_name == github.repository &&"
        " github.actor != 'dependabot[bot]')"
    )
    assert cleanup["permissions"] == {
        "contents": "read", "issues": "write", "pull-requests": "write",
    }
    checkout, retire = cleanup["steps"]
    assert checkout["with"] == {
        "repository": "popcre/ai-devops", "ref": "main", "persist-credentials": False,
    }
    assert retire["run"] == "python3 tools/ci/review-fixer-state.py retire-moved"


def test_review_fixer_keeps_issue_and_sweep_entry_points() -> None:
    fixer = workflow("review-fixer.yml")
    events = fixer.get("on", fixer.get(True))
    assert set(events) == {"issues", "schedule", "workflow_dispatch", "workflow_call"}
    assert events["issues"]["types"] == ["labeled", "closed"]
    condition = fixer["jobs"]["fix"]["if"]
    assert "'review-finding'" in condition
    assert "'ci-red'" in condition
    assert "pull_request_target" not in condition
