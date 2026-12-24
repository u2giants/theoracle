"""Live quality gate for eval runs (repair plan §9 Phase B, step B3).

``decide()`` compares one eval run with the last accepted one and fails when
the mean drops more than 0.05 or any question errored, and (#768 Step 5.5)
when run-mean retrieval or budget-survival recall drops more than 0.10. A passing run is
marked ``accepted`` in ``cmap.eval_run`` and becomes the baseline for the
next run; with no previous accepted run the drop check is skipped. No model
calls happen here — ``brain.eval.run`` produces the run, this module only
compares means and error flags (the new score, not ``score_legacy``).

``python -m brain.eval.gate`` gates the latest stored run (preview/local).
``python -m brain.eval.gate --live`` queues one eval on the deployed brain
(``BRAIN_BASE_URL`` with the shared token in ``BRAIN_SHARED_TOKEN``, sent as
``x-brain-token`` like the web proxy), waits for the run to land and applies
the same rule; a passing run is marked accepted through the brain's own
``POST /eval/runs/{id}/accept`` so the baseline chain survives without CI
touching the database. ``.github/workflows/brain-quality.yml`` runs this after
every verified deploy and nightly.

A failed gate says which kind of failure it is (#546), in ``outcome`` and in
the exit code, so an outage never reads as a quality drop:
``regression`` (answers got worse or failed), ``unmeasured`` (the brain could
not be reached or the run did not finish) and ``no_questions`` (no approved
question exists, so there is nothing to score).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

import httpx

from brain.db import get_pool

logger = logging.getLogger(__name__)

GATE_DROP = 0.05
RECALL_DROP = 0.10
RECALL_KEYS = ("retrieval_recall", "budget_survival_recall")
LIVE_ATTEMPTS = 60
LIVE_INTERVAL_SECONDS = 20.0
HTTP_TIMEOUT_SECONDS = 30.0
# A restart or a busy moment answers 502/503 for a minute or two; only this
# many failed polls in a row count as an outage.
MAX_POLL_ERRORS = 6

PASS = "pass"
REGRESSION = "regression"
UNMEASURED = "unmeasured"
NO_QUESTIONS = "no_questions"
# Not 1 or 2: a crash or a bad argument exits with those and must not be read
# as a verdict on quality.
EXIT_CODES = {PASS: 0, REGRESSION: 10, UNMEASURED: 11, NO_QUESTIONS: 12}
HEADLINES = {
    PASS: "gate PASS",
    REGRESSION: "gate FAIL (quality)",
    UNMEASURED: "gate NOT MEASURED (outage)",
    NO_QUESTIONS: "gate NOT MEASURED (no approved questions)",
}
NO_QUESTIONS_ERROR = "no eval questions"


@dataclass(frozen=True)
class GateDecision:
    """The gate's verdict on one eval run."""

    passed: bool
    reason: str
    run_id: str | None = None
    mean_score: float | None = None
    previous_mean: float | None = None
    drop: float | None = None
    error_count: int = 0
    recall: dict[str, float | None] | None = None
    department_scores: dict[str, float] | None = None
    acceptance: dict[str, Any] | None = None
    failure: str = REGRESSION

    @property
    def outcome(self) -> str:
        """``pass``, or which kind of failure this is."""
        return PASS if self.passed else self.failure


def _unmeasured(reason: str) -> GateDecision:
    """No quality verdict: the run could not be made or read."""
    return GateDecision(passed=False, reason=reason, failure=UNMEASURED)


def _no_questions(reason: str) -> GateDecision:
    return GateDecision(passed=False, reason=reason, failure=NO_QUESTIONS)


def _question_errors(run: Mapping[str, Any]) -> list[str]:
    """Error texts recorded on a run's questions (B2 ``results`` shape)."""
    return [
        str(item.get("error")) for item in run.get("results") or [] if item.get("error")
    ]


def run_recall(run: Mapping[str, Any], key: str) -> float | None:
    """Run-mean of one recall metric (same rule as ``brain.eval.run.run_mean``:
    scored questions that have the value; ``None`` when none do)."""
    values = [
        float(item[key])
        for item in run.get("results") or []
        if item.get("error") is None and item.get(key) is not None
    ]
    if not values:
        return None
    return round(sum(values) / len(values), 4)


def _models(run: Mapping[str, Any]) -> Mapping[str, Any]:
    models = run.get("models")
    return models if isinstance(models, Mapping) else {}


def decide(
    latest: Mapping[str, Any], last_accepted: Mapping[str, Any] | None
) -> GateDecision:
    """FAIL when the mean drops more than 0.05, any question errored, the run
    stopped at its spend cap, or a run-mean recall (#768 Step 5.5) dropped more
    than 0.10 against the last accepted run. With no recall baseline the recall
    rule passes and this run becomes the baseline once accepted."""
    acceptance = acceptance_verdict(latest)
    if acceptance_verdict(last_accepted or {}) is not None or acceptance is not None:
        last_accepted = None
    mean = float(latest.get("mean_score") or 0.0)
    errors = _question_errors(latest)
    run_id = str(latest.get("id") or "") or None
    previous_mean = (
        None if last_accepted is None else float(last_accepted.get("mean_score") or 0.0)
    )
    drop = None if previous_mean is None else round(previous_mean - mean, 4)
    recall = {key: run_recall(latest, key) for key in RECALL_KEYS}
    departments = _models(latest).get("department_scores")
    base = {
        "run_id": run_id,
        "mean_score": mean,
        "previous_mean": previous_mean,
        "drop": drop,
        "recall": recall,
        "department_scores": dict(departments) if isinstance(departments, Mapping) else None,
        "acceptance": acceptance,
    }
    stopped = _models(latest).get("stopped_reason")
    if stopped:
        return GateDecision(
            passed=False, reason=f"run stopped: {stopped}", failure=UNMEASURED, **base
        )
    if errors:
        # Every question failing means nothing was scored; some failing while
        # others answer is a fault in the answers.
        nothing_scored = len(errors) == len(latest.get("results") or [])
        return GateDecision(
            passed=False,
            reason=f"{len(errors)} question error(s): {'; '.join(errors)}",
            error_count=len(errors),
            failure=UNMEASURED if nothing_scored else REGRESSION,
            **base,
        )
    if acceptance is not None:
        status = acceptance.get("status")
        return GateDecision(
            passed=status == "pass",
            reason=f"acceptance {status}",
            failure=REGRESSION if status == "fail" else UNMEASURED,
            **base,
        )
    if drop is not None and drop > GATE_DROP:
        return GateDecision(
            passed=False, reason=f"mean dropped {drop}, more than {GATE_DROP}", **base
        )
    if last_accepted is not None:
        for key in RECALL_KEYS:
            before = run_recall(last_accepted, key)
            now = recall[key]
            if before is None or now is None:
                continue
            fall = round(before - now, 4)
            if fall > RECALL_DROP:
                return GateDecision(
                    passed=False,
                    reason=f"{key} dropped {fall}, more than {RECALL_DROP}",
                    **base,
                )
    reason = "first run, no accepted baseline" if drop is None else "mean held"
    return GateDecision(passed=True, reason=reason, **base)


def acceptance_verdict(run: Mapping[str, Any]) -> dict[str, Any] | None:
    """A2/E1: the separate enterprise result stored by a selection-mode run.

    Reported beside the ordinary regression verdict and never folded into it:
    an ordinary run cannot certify acceptance, and a failed or incomplete
    manifest, group, exception, priority or delivery result keeps it open."""
    report = _models(run).get("acceptance")
    if not isinstance(report, Mapping):
        return None
    return dict(report)


# ------------------------------------------------ A2 sampling contract (#768)


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def manifest_digest(manifest: Mapping[str, Any]) -> str:
    """SHA-256 of a manifest's canonical JSON, as the auditor seals it."""
    return hashlib.sha256(_canonical(dict(manifest))).hexdigest()


def check_manifest(
    manifest: Mapping[str, Any] | None,
    sealed_sha256: str | None,
    family_ids: list[str] | None = None,
    replay: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """Reject a missing, changed or irreproducible manifest before scoring.

    ``replay`` (``inventory_bytes``, ``seed``) is revealed by the auditor at
    the held-out run; without it the draw is unproven and the result stays
    incomplete, never a pass. ``family_ids`` are the families actually
    scored, which must be exactly the selected cases in their order."""
    from brain.eval.run import DRAW_VERSION, deterministic_draw, seed_commitment

    if not manifest or not sealed_sha256:
        return {"status": "fail", "reason": "selection manifest or its sealed digest missing"}
    if manifest_digest(manifest) != sealed_sha256:
        return {"status": "fail", "reason": "selection manifest changed after sealing"}
    if manifest.get("algorithm") != DRAW_VERSION:
        return {"status": "fail", "reason": f"unknown draw algorithm {manifest.get('algorithm')!r}"}
    selected = [str(x) for x in manifest.get("selected") or []]
    if not selected:
        return {"status": "fail", "reason": "selection manifest selects nothing"}
    if family_ids is not None and [str(x) for x in family_ids] != selected:
        return {"status": "fail", "reason": "scored questions differ from the sealed selection"}
    if not replay:
        return {"status": "incomplete", "reason": "draw not yet replayed (seed not revealed)"}
    seed = str(replay.get("seed") or "")
    if seed_commitment(seed) != manifest.get("seed_commitment"):
        return {"status": "fail", "reason": "seed does not match its commitment"}
    raw = bytes(replay.get("inventory_bytes") or b"")
    if hashlib.sha256(raw).hexdigest() != manifest.get("inventory_sha256"):
        return {"status": "fail", "reason": "inventory does not match its sealed digest"}
    records = [json.loads(line) for line in raw.decode().splitlines() if line.strip()]
    again = deterministic_draw(records, dict(manifest.get("spec") or {}), seed)
    if again["shortfalls"]:
        return {"status": "fail", "reason": "replay has unmet selection quotas"}
    for key in ("selected", "reserves", "excluded", "locked_links"):
        if again[key] != manifest.get(key):
            return {"status": "fail", "reason": f"replay does not reproduce {key}"}
    if manifest.get("partition") != "pilot":
        tags = manifest.get("tags") or {}
        rankable = {
            ref.get("question_id")
            for ref in manifest.get("references") or []
            if ref.get("decision") is True
            and ref.get("leading_driver")
            and not ref.get("insufficient_evidence")
        }
        covered = set()
        for family in selected:
            tag = tags.get(family, {})
            if (
                tag.get("partition", "unseen") in ("unseen", "supplement")
                and tag.get("exception")
                and tag.get("decision")
                and tag.get("question_id") in rankable
            ):
                covered.update(tag.get("groups") or [])
        if set(manifest.get("registered_groups") or []) - covered:
            return {
                "status": "fail",
                "reason": "replay lacks a rankable exception in a registered group",
            }
    return {"status": "pass", "reason": "manifest sealed and draw reproduced"}


def check_reference_freeze(
    references: list[Mapping[str, Any]],
    frozen_sha256: str | None = None,
    *,
    histories: list[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """A2 decision references: every advice case needs a first action (or the
    registered missing evidence and next check), tied ranks need a tie rule,
    and any change after freezing invalidates the assessment."""
    problems: list[str] = []
    for ref in references:
        rid = str(ref.get("question_id") or "?")
        if not ref.get("decision"):
            continue
        uncertain = ref.get("insufficient_evidence")
        if uncertain:
            if not (uncertain.get("missing_evidence") and uncertain.get("next_check")):
                problems.append(f"{rid}: uncertainty without missing evidence and next check")
            continue
        if not ref.get("leading_driver"):
            problems.append(f"{rid}: no leading driver")
        if not ref.get("first_action"):
            problems.append(f"{rid}: no first action")
        ranks = [alt.get("rank") for alt in ref.get("alternatives") or []]
        if len(ranks) != len(set(ranks)) and not ref.get("tie_rule"):
            problems.append(f"{rid}: tied rank without a tie rule")
    frozen = [dict(ref) for ref in references]
    payload = (
        frozen if histories is None else {"references": frozen, "histories": histories}
    )
    if frozen_sha256 is not None and (
        hashlib.sha256(_canonical(payload)).hexdigest() != frozen_sha256
    ):
        problems.append("references changed after freezing")
    if problems:
        return {"status": "fail", "problems": problems}
    return {"status": "pass", "problems": []}


def check_auditor(auditor: str | None, implementers: list[str]) -> dict[str, str]:
    """A1/A2: no implementation author may certify references; no auditor
    leaves the proof open rather than passing it."""
    if not isinstance(auditor, str) or not auditor.strip():
        return {"status": "incomplete", "reason": "no independent auditor assigned"}
    if any(
        auditor.strip().casefold() == name.strip().casefold() for name in implementers
    ):
        return {"status": "fail", "reason": "auditor is also an implementation author"}
    return {"status": "pass", "reason": "independent auditor"}


def run_gate() -> GateDecision:
    """Gate the newest stored run and mark it accepted when it passes."""
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT id::text, created_at, mean_score, results, models "
            "FROM cmap.eval_run ORDER BY created_at DESC, id DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return _unmeasured("no eval run to gate")
        latest = {
            "id": row[0],
            "mean_score": row[2],
            "results": row[3],
            "models": row[4],
        }
        prior = conn.execute(
            "SELECT id::text, mean_score, results FROM cmap.eval_run "
            "WHERE accepted AND NOT COALESCE(models ? 'acceptance', false) "
            "AND (created_at, id) < (%s::timestamptz, %s::uuid) "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (row[1], row[0]),
        ).fetchone()
        last_accepted = (
            None
            if prior is None
            else {"id": prior[0], "mean_score": prior[1], "results": prior[2]}
        )
        decision = decide(latest, last_accepted)
        if decision.passed and decision.acceptance is None:
            conn.execute(
                "UPDATE cmap.eval_run SET accepted = true WHERE id = %s",
                (row[0],),
            )
        conn.commit()
    logger.info(
        "gate %s run=%s: %s",
        "PASS" if decision.passed else "FAIL",
        row[0],
        decision.reason,
    )
    return decision


def _run_payload(base: str, headers: dict[str, str]) -> dict[str, Any]:
    response = httpx.get(
        f"{base}/eval/runs",
        headers=headers,
        params={"limit": 100},
        timeout=HTTP_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return dict(response.json())


def _accept_remote(base: str, headers: dict[str, str], run_id: str) -> None:
    """Mark a passing run accepted through the brain's own endpoint."""
    response = httpx.post(
        f"{base}/eval/runs/{run_id}/accept",
        headers=headers,
        timeout=HTTP_TIMEOUT_SECONDS,
    )
    response.raise_for_status()


def live_gate(
    base: str,
    token: str,
    attempts: int = LIVE_ATTEMPTS,
    interval: float = LIVE_INTERVAL_SECONDS,
) -> GateDecision:
    """Queue one eval on the deployed brain, wait for its run, gate it."""
    headers = {"x-brain-token": token}
    try:
        before = {
            str(run.get("id")) for run in _run_payload(base, headers).get("runs") or []
        }
        response = httpx.post(
            f"{base}/eval/run", headers=headers, timeout=HTTP_TIMEOUT_SECONDS
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        return _unmeasured(f"eval endpoint error: {exc}")
    queued = response.json()
    if queued.get("reason") == NO_QUESTIONS:
        return _no_questions(str(queued.get("detail") or NO_QUESTIONS_ERROR))
    logger.info("live gate: eval queued=%s", queued.get("queued"))
    poll_errors = 0
    job: Mapping[str, Any] = {}
    for _ in range(attempts):
        time.sleep(interval)
        try:
            payload = _run_payload(base, headers)
        except httpx.HTTPError as exc:
            poll_errors += 1
            if poll_errors >= MAX_POLL_ERRORS:
                return _unmeasured(f"run list error, {poll_errors} in a row: {exc}")
            continue
        poll_errors = 0
        runs = list(payload.get("runs") or [])
        for position, run in enumerate(runs):
            if str(run.get("id")) in before:
                continue
            last_accepted = next(
                (
                    item
                    for item in runs[position + 1 :]
                    if item.get("accepted") and acceptance_verdict(item) is None
                ),
                None,
            )
            decision = decide(run, last_accepted)
            if decision.passed and decision.acceptance is None:
                try:
                    _accept_remote(base, headers, str(run.get("id")))
                except httpx.HTTPError as exc:
                    # A passing run that cannot be recorded as the baseline
                    # must fail loudly, or the drop check loses its reference.
                    return replace(
                        decision,
                        passed=False,
                        failure=UNMEASURED,
                        reason=(
                            f"quality check passed but the accept call failed: "
                            f"{exc} (run not recorded as the baseline)"
                        ),
                    )
            return decision
        job = payload.get("latest_job") or {}
        # A job that errored is a gate failure even while A2's retry logic
        # re-queues it: the plan fails the gate on "any error occurs", and
        # waiting out the backoff only delays the same verdict.
        if job.get("state") == "failed" or job.get("error"):
            error = str(job.get("error") or "no error text")
            if NO_QUESTIONS_ERROR in error:
                return _no_questions(f"eval job failed: {error}")
            return _unmeasured(f"eval job failed: {error}")
    return _unmeasured(
        "timed out waiting for the eval run "
        f"(eval job {job.get('state') or 'not seen'})"
    )


def _summary(decision: GateDecision) -> str:
    parts = [f"{HEADLINES[decision.outcome]}: {decision.reason}"]
    if decision.run_id:
        parts.append(f"run {decision.run_id}")
    if decision.mean_score is not None:
        parts.append(f"mean {decision.mean_score}")
    if decision.previous_mean is not None:
        parts.append(
            f"last accepted mean {decision.previous_mean} (drop {decision.drop})"
        )
    if decision.recall:
        parts.append(
            ", ".join(f"{key} {value}" for key, value in decision.recall.items())
        )
    if decision.acceptance:
        parts.append(f"acceptance {decision.acceptance.get('status')} (separate decision)")
    if decision.department_scores:
        parts.append(
            "per department: "
            + ", ".join(
                f"{name} {score}" for name, score in decision.department_scores.items()
            )
        )
    return " | ".join(parts)


def main(argv: list[str] | None = None) -> int:
    """Shell entry point: ``python -m brain.eval.gate [--live]``."""
    parser = argparse.ArgumentParser(
        description="Gate the Company Map eval runs (mean drop > 0.05 or errors fail)."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="queue a run on the deployed brain and gate it (BRAIN_BASE_URL)",
    )
    args = parser.parse_args(argv)
    if args.live:
        base = (os.environ.get("BRAIN_BASE_URL") or "").rstrip("/")
        token = os.environ.get("BRAIN_SHARED_TOKEN") or ""
        if not base or not token:
            print("BRAIN_BASE_URL and BRAIN_SHARED_TOKEN are required with --live")
            return EXIT_CODES[UNMEASURED]
        decision = live_gate(base, token)
    else:
        decision = run_gate()
    print(_summary(decision))
    return EXIT_CODES[decision.outcome]


if __name__ == "__main__":
    sys.exit(main())
