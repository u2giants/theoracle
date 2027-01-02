"""Plan-approved historical snapshots and optional prepaid Colab batch work."""

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from ops.queue import BACKFILL_TIER, Queue

BackfillDecision = Literal["arm_b_full_backfill", "arm_c_forward_only"]
ColabTask = Literal["embedding", "reranking"]

# evals/bakeoffs/2026-12-31-ops-four-arm-trial.md: C 44/44, B 43/44.
# Q49 keeps extraction forward-only. Q51 embeddings run separately.
RECORDED_DECISION: BackfillDecision = "arm_c_forward_only"


@dataclass(frozen=True)
class BlindTrial:
    """Stage 5.3 percentage-point gains and counts from the sealed trial."""

    gain_over_a: float
    gain_over_c: float
    join_precision: float
    recall: float
    additional_wrong_statements: int
    unauthorized_disclosures: int

    def decide(self) -> BackfillDecision:
        if (
            15 <= self.gain_over_a <= 100
            and 10 <= self.gain_over_c <= 100
            and 0.85 <= self.join_precision <= 1
            and 0.80 <= self.recall <= 1
            and self.additional_wrong_statements <= 0
            and self.unauthorized_disclosures == 0
        ):
            return "arm_b_full_backfill"
        return "arm_c_forward_only"


@dataclass(frozen=True)
class HistoricalSnapshot:
    work_piece_key: str
    node_id: int
    revision_ids: tuple[int, ...]
    input_fingerprint: str
    last_activity_at: datetime
    operational: bool
    active: bool = False


@dataclass(frozen=True)
class Backfill:
    queue: Queue
    decision: BackfillDecision
    recent_since: datetime
    prepaid_colab: bool = False

    def __post_init__(self) -> None:
        if self.recent_since.utcoffset() is None:
            raise ValueError("the recent-activity cutoff needs a time zone")

    def _authorized(self) -> bool:
        return self.decision == "arm_b_full_backfill" and RECORDED_DECISION == "arm_b_full_backfill"

    def enqueue(self, snapshots: Iterable[HistoricalSnapshot]) -> list[int]:
        """Only complete operational snapshots within the approved active/recent scope."""
        if not self._authorized():
            return []
        job_ids = []
        for snapshot in snapshots:
            if not snapshot.operational or not snapshot.revision_ids:
                continue
            if snapshot.last_activity_at.utcoffset() is None:
                raise ValueError("snapshot activity needs a time zone")
            if not snapshot.active and snapshot.last_activity_at < self.recent_since:
                continue
            job_id = self.queue.enqueue(
                snapshot.work_piece_key, "observations", snapshot.input_fingerprint,
                {"node_id": snapshot.node_id, "batch_ids": list(snapshot.revision_ids),
                 "mode": "backfill", "cutoff_iso": self.recent_since.isoformat()},
                priority_tier=BACKFILL_TIER,
            )
            if job_id is not None:
                job_ids.append(job_id)
        return job_ids

    def emit_colab(
        self, batch_key: str, task: ColabTask, batch_ids: tuple[int, ...],
        *, input_fingerprint: str, approved: bool,
    ) -> int | None:
        """Emit ID-only work for the separate Colab claim lane."""
        if (
            not self._authorized() or not self.prepaid_colab
            or not approved or not batch_ids
        ):
            return None
        if task not in ("embedding", "reranking"):
            raise ValueError("unsupported Colab task")
        stage = f"colab_{task}"
        fingerprint = hashlib.sha256(
            f"{input_fingerprint}:{stage}:{','.join(map(str, batch_ids))}".encode(),
        ).hexdigest()
        return self.queue.enqueue(
            batch_key, stage, fingerprint, {"batch_ids": list(batch_ids), "mode": stage},
            priority_tier=BACKFILL_TIER,
        )
