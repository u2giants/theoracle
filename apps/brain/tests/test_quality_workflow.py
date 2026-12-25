"""#546: how the "Brain quality gate" workflow reports each outcome.

Runs the workflow's own shell with stand-ins for ``uv`` (the gate) and ``gh``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from brain.eval import gate

WORKFLOW = Path(__file__).resolve().parents[3] / ".github/workflows/brain-quality.yml"
JOBS = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
BASH = shutil.which("bash")
FAKE_UV = '#!/bin/bash\necho "gate says $GATE_STATUS"\nexit "$GATE_STATUS"\n'
# Every label has an open issue named after it, so each close is visible.
FAKE_GH = """#!/bin/bash
echo "$*" >> "$GH_CALLS"
if [ "$1 $2" = "issue list" ]; then echo "$4"; fi
"""


def _bash(script: str, cwd: Path, env: dict[str, str]) -> int:
    path = cwd / "step.sh"
    path.write_text(script, encoding="utf-8", newline="\n")
    done = subprocess.run(
        [str(BASH), "-e", path.as_posix()], cwd=cwd, env={**os.environ, **env}, timeout=60
    )
    return done.returncode


def _workflow(tmp_path: Path, status: int) -> tuple[str, str, str]:
    """(conclusion of the ``live eval gate`` job, run summary, gh calls)."""
    tools = tmp_path / "bin"
    tools.mkdir()
    (tmp_path / "apps/brain").mkdir(parents=True)
    for name, text in (("uv", FAKE_UV), ("gh", FAKE_GH)):
        (tools / name).write_text(text, encoding="utf-8", newline="\n")
        (tools / name).chmod(0o755)
    files = {
        key: tmp_path / key for key in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "GH_CALLS")
    }
    for path in files.values():
        path.touch()
    env = {
        **{key: path.as_posix() for key, path in files.items()},
        "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
        "RUNNER_TEMP": tmp_path.as_posix(),
        "GATE_STATUS": str(status),
        "GITHUB_SERVER_URL": "https://github.example",
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_RUN_ID": "1",
    }
    step = next(s for s in JOBS["measure"]["steps"] if s.get("id") == "gate")
    assert _bash(step["run"], tmp_path, env) == 0
    lines = files["GITHUB_OUTPUT"].read_text(encoding="utf-8").splitlines()
    outputs = dict(line.split("=", 1) for line in lines)

    assert JOBS["gate"]["if"] == "needs.measure.outputs.status != '12'"
    if outputs["status"] == "12":
        conclusion = "skipped"
    else:
        verdict = {"STATUS": outputs["status"], "VERDICT": outputs["verdict"]}
        code = _bash(JOBS["gate"]["steps"][0]["run"], tmp_path, {**env, **verdict})
        conclusion = "failure" if code else "success"
    return (
        conclusion,
        files["GITHUB_STEP_SUMMARY"].read_text(encoding="utf-8"),
        files["GH_CALLS"].read_text(encoding="utf-8"),
    )


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize(
    ("status", "conclusion", "reported", "closed"),
    [
        (gate.EXIT_CODES[gate.PASS], "success", None, {"unmeasured", "no-questions"}),
        (
            gate.EXIT_CODES[gate.REGRESSION],
            "failure",
            "regression",
            {"unmeasured", "no-questions"},
        ),
        # An outage and a timeout are both "unmeasured" (test_eval_gate.py).
        (gate.EXIT_CODES[gate.UNMEASURED], "failure", "unmeasured", set()),
        (gate.EXIT_CODES[gate.NO_QUESTIONS], "skipped", None, {"unmeasured"}),
        # The gate itself crashed.
        (1, "failure", "unmeasured", set()),
    ],
)
def test_workflow_reports_each_outcome(
    tmp_path: Path, status: int, conclusion: str, reported: str | None, closed: set[str]
) -> None:
    result, summary, calls = _workflow(tmp_path, status)
    assert result == conclusion
    assert f"gate says {status}" in summary
    assert ("no evaluation question is approved yet" in summary) == (
        conclusion == "skipped"
    )
    for kind in ("regression", "unmeasured", "no-questions"):
        assert (f"issue comment quality-{kind}" in calls) == (kind == reported)
        assert (f"issue close quality-{kind}" in calls) == (kind in closed)
