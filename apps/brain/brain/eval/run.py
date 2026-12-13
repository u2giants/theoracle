"""Evaluation harness: the cross-source questions (plan step 11).

``run_eval()`` answers every ``cmap.eval_question`` through the step-9
``answer_question`` (mode ``auto``), grades each answer against its expected
points with the frontier model (``prompts/grade.md``) and writes one
``cmap.eval_run`` row (repair plan B2). Score per question =
0.6 x covered points (the legacy formula: covered / total minus 0.2 per
contradicted point, floored at 0) + 0.2 x expected sources actually cited
+ 0.2 x share of sentences supported. ``score_legacy`` keeps the legacy
formula's number (also as the run's ``mean_score_legacy``) for three runs
of continuity. Abstention questions score 1 only when the answer declines
(``prompts/decline_check.md``, judged on the grade seat). A failed answer is
reported as ``error``, kept out of the mean and fails the run.

Job ``evaluate`` runs it in the worker; ``python -m brain.eval.run`` runs it
from a shell (``--seed`` first refreshes source-backed process questions).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx

from brain.answer.answer import (
    AnswerError,
    answer_question,
    parse_model_json,
    supported_share_of,
)
from brain.config import Settings, get_settings
from brain.db import get_pool
from brain.eval.gate import (
    check_auditor,
    check_manifest,
    check_reference_freeze,
    run_gate,
)
from brain.eval.metrics import (
    delivery_quota,
    exception_results,
    group_results,
    overall_status,
    partition_total,
    priority_results,
    question_correct,
    run_mean,
    shows_raw_mail,
)
from brain.llm import post_chat_with_rescue
from brain.relation_quality import relation_mix
from brain.seats import (
    CODEX_PREFIX,
    frontier_model,
    grade_api_model,
    seat_report,
    stage_model,
)

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"
GRADE_PROMPT_PATH = PROMPTS_DIR / "grade.md"
DECLINE_PROMPT_PATH = PROMPTS_DIR / "decline_check.md"
HASHED_PROMPTS = (
    "answer_local.md",
    "answer_global.md",
    "answer_map.md",
    "grade.md",
    "decline_check.md",
    "support_check.md",
    "support_rewrite.md",
)
SEED_PATH = Path(__file__).resolve().parents[2] / "eval" / "questions.seed.json"
B1_SEED_PATH = Path(__file__).resolve().parents[2] / "eval" / "questions.b1.json"
MULTIHOP_PATH = Path(__file__).resolve().parents[2] / "eval" / "questions.multihop.json"
RETIRED_SEED_PATH = SEED_PATH.with_name("questions.retired.json")
DRAFT_RETIREMENT_PATHS = (SEED_PATH, B1_SEED_PATH, MULTIHOP_PATH, RETIRED_SEED_PATH)
SEED_AUTHOR = "seed"
CONTRADICTION_PENALTY = 0.2
POINTS_WEIGHT = 0.6
SOURCES_WEIGHT = 0.2
SUPPORT_WEIGHT = 0.2
GRADE_ATTEMPTS = 3
MAX_TOKENS = 800
# Spend estimate for the per-run cap (#768 Step 5.5): model tokens at a
# conservative blended price, plus a floor per question so a provider that
# reports no usage still counts against the cap.
EST_USD_PER_1K_TOKENS = 0.01
EST_USD_PER_QUESTION = 0.02


class EvalError(RuntimeError):
    """Raised when an eval run or a grading call cannot complete."""


# ------------------------------------------------------------------ model IO


CODEX_TIMEOUT_SECONDS = 300


def _post_codex(messages: list[dict[str, Any]], model: str) -> dict[str, Any]:
    """Grade through ``codex exec`` (ChatGPT subscription); chat-shaped reply."""
    prompt = "\n\n".join(str(m.get("content", "")) for m in messages)
    prompt += "\n\nReply with the JSON object only."
    with tempfile.TemporaryDirectory() as work:
        out = Path(work) / "reply.txt"
        try:
            done = subprocess.run(
                [
                    shutil.which("codex") or "codex",
                    "exec", "--ephemeral", "--skip-git-repo-check",
                    "--ignore-user-config",
                    "--disable", "shell_tool", "--disable", "view_image",
                    "--disable", "apps", "--disable", "plugins",
                    "--disable", "browser_use", "--disable", "in_app_browser",
                    "--disable", "image_generation",
                    "--disable", "multi_agent", "--disable", "multi_agent_v2",
                    "-c", 'web_search="disabled"',
                    "-s", "read-only", "-m", model, "-o", str(out), "-",
                ],
                input=prompt, cwd=work, capture_output=True, text=True,
                encoding="utf-8", timeout=CODEX_TIMEOUT_SECONDS, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise EvalError(f"codex exec failed: {exc}") from exc
        if done.returncode != 0 or not out.exists():
            tail = (done.stderr or done.stdout or "").strip()[-300:]
            raise EvalError(f"codex exec exited {done.returncode}: {tail}")
        content = out.read_text(encoding="utf-8")
    return {"choices": [{"message": {"content": content}}]}


def _post_chat(messages: list[dict[str, Any]], settings: Settings) -> dict[str, Any]:
    """POST one frontier grading request in JSON mode.

    A ``codex-cli/<model>`` grade seat runs on the signed-in Codex CLI (ChatGPT
    subscription); if the CLI fails, the same model is called on the OpenAI API.
    """
    model = stage_model(settings, "grade")
    if model is None:
        raise EvalError("BRAIN_EVAL_MODEL or BRAIN_FRONTIER_MODEL is not set")
    if model.startswith(CODEX_PREFIX):
        bare = model[len(CODEX_PREFIX):]
        try:
            return _post_codex(messages, bare)
        except EvalError as exc:
            logger.warning("codex grader unavailable, using OpenAI API: %s", exc)
            model = grade_api_model(model)
    return post_chat_with_rescue(
        {
            "model": model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": MAX_TOKENS,
            "response_format": {"type": "json_object"},
        },
        settings=settings,
        timeout=120.0,
        error_cls=EvalError,
        label="grade",
    )


# ------------------------------------------------------------------- scoring


def prompt_hashes() -> dict[str, str]:
    """sha256 of every prompt that shapes an eval result."""
    return {
        name: hashlib.sha256((PROMPTS_DIR / name).read_bytes()).hexdigest()
        for name in HASHED_PROMPTS
    }


def model_manifest(settings: Settings) -> dict[str, Any]:
    """Which models produce an eval run, kept so bake-off runs compare honestly."""
    return {
        "answer": stage_model(settings, "answer"),
        "grade": stage_model(settings, "grade"),
        "stages": {
            stage: seat["model"] for stage, seat in seat_report(settings).items()
        },
        "chat": stage_model(settings, "answer"),
        "eval": stage_model(settings, "grade"),
        "frontier": frontier_model(settings),
        "vision": stage_model(settings, "vision"),
        "embed": stage_model(settings, "embed"),
        "decision_model": stage_model(settings, "decision"),
    }


def _extraction_models() -> dict[str, int]:
    """Row counts per model behind the stored graph content."""
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT COALESCE(model, 'unknown'), count(*) "
            "FROM cmap.extraction GROUP BY 1"
        ).fetchall()
    return {str(row[0]): int(row[1]) for row in rows}


def score_grade(total: int, covered: list[int], contradicted: list[int]) -> float:
    """covered / total minus 0.2 per contradicted point, floored at 0."""
    if total <= 0:
        return 0.0
    raw = len(covered) / total - CONTRADICTION_PENALTY * len(contradicted)
    return round(max(0.0, raw), 4)


def composite_score(points: float, sources: float, support: float) -> float:
    """0.6 x covered points + 0.2 x sources cited + 0.2 x sentences supported."""
    return round(
        POINTS_WEIGHT * points + SOURCES_WEIGHT * sources + SUPPORT_WEIGHT * support,
        4,
    )


def sources_share(expected_titles: list[str], cited_hits: list[str]) -> float:
    """Fraction of expected source titles the answer cited (1.0 when none expected)."""
    if not expected_titles:
        return 1.0
    return round(len(cited_hits) / len(expected_titles), 4)


def supported_sentence_share(answer_md: str, citations: list[dict[str, Any]]) -> float:
    """Share of answer sentences H1 reports as supported (H1's seam).

    H1's per-sentence check marks every sentence it cannot vouch for —
    ``(unsupported — my inference)`` after its rewrite attempt, ``(uncited)``
    when the sentence carries no citation, ``(verifying)`` when the check has
    not run — and returns the same share with the answer. This reads those
    marks through ``supported_share_of``: a sentence counts as supported when
    it carries a kept ``[n]`` marker and none of those marks. The scoring
    formula does not change.
    """
    return supported_share_of(answer_md, citations)


def _indexes(value: Any, total: int) -> list[int]:
    out: list[int] = []
    if not isinstance(value, list):
        return out
    for item in value:
        try:
            index = int(item)
        except (TypeError, ValueError):
            continue
        if 0 <= index < total and index not in out:
            out.append(index)
    return out


def normalize_grade(raw: dict[str, Any], total: int) -> dict[str, list[int]]:
    """Clean a grader reply: valid indexes only, each point in one list.

    Contradicted wins over covered; every point the grader skipped is missing.
    """
    contradicted = _indexes(raw.get("contradicted"), total)
    covered = [i for i in _indexes(raw.get("covered"), total) if i not in contradicted]
    missing = [i for i in range(total) if i not in covered and i not in contradicted]
    return {"covered": covered, "missing": missing, "contradicted": contradicted}


def render_grade_prompt(question: str, points: list[str], answer_md: str) -> str:
    """Fill ``prompts/grade.md`` for one answer."""
    template = GRADE_PROMPT_PATH.read_text(encoding="utf-8")
    rendered_points = "\n".join(
        f"{index}. {point}" for index, point in enumerate(points)
    )
    return (
        template.replace("{{question}}", question)
        .replace("{{points}}", rendered_points)
        .replace("{{answer}}", answer_md.strip() or "(empty answer)")
    )


def _content(body: dict[str, Any]) -> str:
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise EvalError("grade response has no message content") from exc
    if isinstance(content, list):
        content = "".join(
            str(part.get("text", "")) for part in content if isinstance(part, dict)
        )
    if not isinstance(content, str):
        raise EvalError("grade response has no message content")
    return content


def grade_answer(
    question: str,
    points: list[str],
    answer_md: str,
    settings: Settings,
    usage: dict[str, int],
    *,
    instructions: str = "",
) -> dict[str, list[int]]:
    """Ask the frontier model which expected points the answer covers."""
    prompt = instructions + render_grade_prompt(question, points, answer_md)
    last_error: Exception | None = None
    for _attempt in range(GRADE_ATTEMPTS):
        try:
            body = _post_chat([{"role": "user", "content": prompt}], settings)
            usage["grade_calls"] = usage.get("grade_calls", 0) + 1
            tokens = (body.get("usage") or {}).get("total_tokens")
            if isinstance(tokens, int):
                usage["grade_tokens"] = usage.get("grade_tokens", 0) + tokens
            raw = parse_model_json(
                _content(body), ("covered", "missing", "contradicted")
            )
            return normalize_grade(raw, len(points))
        except (EvalError, AnswerError, httpx.HTTPError) as exc:
            logger.warning("grade call failed: %s", exc)
            last_error = exc
    raise EvalError("grading failed after retries") from last_error


def render_decline_prompt(question: str, answer_md: str) -> str:
    """Fill ``prompts/decline_check.md`` for one answer."""
    template = DECLINE_PROMPT_PATH.read_text(encoding="utf-8")
    return template.replace("{{question}}", question).replace(
        "{{answer}}", answer_md.strip() or "(empty answer)"
    )


def judge_decline(
    question: str,
    answer_md: str,
    settings: Settings,
    usage: dict[str, int],
    *,
    allow_next_check: bool = False,
) -> bool:
    """Ask the grade seat whether the answer declines to answer at all."""
    prompt = render_decline_prompt(question, answer_md)
    if allow_next_check:
        prompt = (
            "For this decision question, identifying missing evidence and proposing a next "
            "check is compatible with declining, provided the answer asserts no unproven "
            "facts and does not rank the causes.\n\n" + prompt
        )
    last_error: Exception | None = None
    for _attempt in range(GRADE_ATTEMPTS):
        try:
            body = _post_chat([{"role": "user", "content": prompt}], settings)
            usage["grade_calls"] = usage.get("grade_calls", 0) + 1
            tokens = (body.get("usage") or {}).get("total_tokens")
            if isinstance(tokens, int):
                usage["grade_tokens"] = usage.get("grade_tokens", 0) + tokens
            raw = parse_model_json(_content(body), ())
            declines = raw.get("declines")
            if not isinstance(declines, bool):
                raise AnswerError("decline response has no boolean 'declines'")
            return declines
        except (EvalError, AnswerError, httpx.HTTPError) as exc:
            logger.warning("decline check failed: %s", exc)
            last_error = exc
    raise EvalError("decline check failed after retries") from last_error


def _fold(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def cited_expected(expected_titles: list[str], cited_titles: list[str]) -> list[str]:
    """Expected source titles the answer cited (case-insensitive containment)."""
    folded = [_fold(title) for title in cited_titles if title.strip()]
    hits: list[str] = []
    for expected in expected_titles:
        needle = _fold(expected)
        if needle and any(needle in title or title in needle for title in folded):
            hits.append(expected)
    return hits


def _titles(items: Any) -> list[str]:
    """Distinct non-empty titles of retrieval-trace items, in order."""
    if not isinstance(items, list):
        return []
    titles = [str(item.get("title") or "") for item in items if isinstance(item, dict)]
    return [title for title in dict.fromkeys(titles) if title.strip()]


def recall_share(expected_titles: list[str], found_titles: list[str]) -> float | None:
    """Share of expected source titles found among trace titles.

    ``None`` when nothing is expected (the question does not count toward the
    run mean, unlike ``sources_share`` which scores it 1.0).
    """
    if not expected_titles:
        return None
    hits = cited_expected(expected_titles, found_titles)
    return round(len(hits) / len(expected_titles), 4)


def department_means(results: list[dict[str, Any]]) -> dict[str, float]:
    """Mean score per department over scored questions (#768 Step 5.5)."""
    groups: dict[str, list[float]] = {}
    for item in results:
        if item.get("error") is not None:
            continue
        name = str(item.get("department") or "Unscoped")
        groups.setdefault(name, []).append(float(item.get("score") or 0.0))
    return {
        name: round(sum(values) / len(values), 4)
        for name, values in sorted(groups.items())
    }


def estimated_usd(usage: dict[str, int], questions_done: int) -> float:
    """Estimated spend of a run so far: tokens used plus a per-question floor."""
    tokens = sum(
        int(value) for key, value in usage.items() if key.endswith("_tokens")
    )
    return round(
        tokens / 1000 * EST_USD_PER_1K_TOKENS + questions_done * EST_USD_PER_QUESTION,
        4,
    )


def load_hops(path: Path = MULTIHOP_PATH) -> dict[str, list[dict[str, Any]]]:
    """Per-hop required evidence titles of the multi-hop diagnostic fixtures,
    keyed by question text (#768 Step 5.3; no runtime decomposer)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        questions = data["questions"]
        if not isinstance(questions, list):
            raise ValueError("questions must be a list")
        by_question = {}
        for item in questions:
            question = item["question"]
            hops = item["hops"]
            if not isinstance(question, str) or not question.strip():
                raise ValueError("expected a non-empty question")
            if not isinstance(hops, list):
                raise ValueError("hops must be a list")
            for hop in hops:
                titles = hop["required_source_titles"]
                if not isinstance(hop["hop"], str) or not isinstance(titles, list):
                    raise ValueError("expected a hop label and source title list")
                if not all(isinstance(title, str) for title in titles):
                    raise ValueError("expected string source titles")
            by_question[_fold(question)] = hops
            if previous_question := item.get("previous_question"):
                if not isinstance(previous_question, str):
                    raise ValueError("expected a string for previous question")
                by_question[_fold(previous_question)] = hops
        return by_question
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("Skipping multi-hop diagnostics from %s: %s", path, exc)
        return {}



def hop_recall(
    hops: list[dict[str, Any]], retrieved: list[str], kept: list[str]
) -> list[dict[str, Any]]:
    """For each hop: which required titles were retrieved and which survived."""
    out: list[dict[str, Any]] = []
    for hop in hops:
        required = [str(title) for title in hop.get("required_source_titles") or []]
        out.append(
            {
                "hop": str(hop.get("hop") or ""),
                "required": required,
                "retrieved": cited_expected(required, retrieved),
                "kept": cited_expected(required, kept),
                "retrieval_recall": recall_share(required, retrieved),
                "budget_survival_recall": recall_share(required, kept),
            }
        )
    return out


# ---------------------------------------------------------------------- run


def load_questions() -> list[dict[str, Any]]:
    """Every approved, not-retired eval question, in a stable order (plan B1:
    only owner-approved questions count toward the eval bar)."""
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT q.id::text, q.question, q.expected_points, "
            "q.expected_source_titles, q.author, q.abstention, f.name "
            "FROM cmap.eval_question q "
            "LEFT JOIN cmap.function f ON f.id = q.function_id "
            "WHERE q.approved_at IS NOT NULL AND q.retired_at IS NULL "
            "ORDER BY q.question"
        ).fetchall()
    return [
        {
            "id": row[0],
            "question": row[1],
            "expected_points": list(row[2]),
            "expected_source_titles": list(row[3]),
            "author": row[4],
            "abstention": bool(row[5]),
            "department": row[6],
        }
        for row in rows
    ]


def load_seed(path: Path = SEED_PATH) -> int:
    """Insert the seed questions not already present; return how many."""
    data = json.loads(path.read_text(encoding="utf-8"))
    added = 0
    with get_pool().connection() as conn:
        for item in data["questions"]:
            row = conn.execute(
                "INSERT INTO cmap.eval_question "
                "(question, expected_points, expected_source_titles, author, "
                "abstention, recommendation) "
                "SELECT %s, %s, %s, %s, %s, %s WHERE NOT EXISTS "
                "(SELECT 1 FROM cmap.eval_question WHERE question = %s) RETURNING id",
                (
                    item["question"],
                    item["expected_points"],
                    item["expected_source_titles"],
                    SEED_AUTHOR,
                    bool(item.get("abstention", False)),
                    item.get("recommendation"),
                    item["question"],
                ),
            ).fetchone()
            if row is not None:
                added += 1
        conn.commit()
    return added


# ------------------------------------------- A2 deterministic selection (#768)
#
# Same algorithm as evals/oracle-acceptance/draw.py (``a2-draw-2``), owned by
# the independent auditor; tests/test_evidence_eval.py proves the two agree.
# The auditor seals the manifest (selected ids, reserves, exclusions, seed
# commitment, inventory digest) and its SHA-256; the brain only replays it.

DRAW_VERSION = "a2-draw-2"
PARTITION_BARS = {"pilot": (34, 40), "unseen": (152, 160)}


def _draw_rank(seed: str, family_id: str) -> str:
    return hashlib.sha256(seed.encode() + b"\x00" + family_id.encode()).hexdigest()


def seed_commitment(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()


def deterministic_draw(
    records: list[dict[str, Any]], spec: dict[str, Any], seed: str
) -> dict[str, Any]:
    """Replay of ``a2-draw-2``: quotas most constrained first, ties by
    registered order then seed rank; reports shortfalls, never shrinks."""
    ids = [r["family_id"] for r in records]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate family_id in inventory")
    locked = set(spec.get("locked_links", ()))
    excluded = [[r["family_id"], r["excluded"]] for r in records if r.get("excluded")]
    pool = sorted(
        (r for r in records if not r.get("excluded")),
        key=lambda r: _draw_rank(seed, r["family_id"]),
    )
    caps = dict(spec.get("caps", {}))
    selected: list[dict[str, Any]] = []
    taken: set[str] = set()

    def fits(r: dict[str, Any]) -> bool:
        if r["family_id"] in taken or locked & set(r.get("links", [])):
            return False
        category = r.get("category")
        return category not in caps or sum(
            s.get("category") == category for s in selected
        ) < caps[category]

    def take(r: dict[str, Any]) -> None:
        selected.append(r)
        taken.add(r["family_id"])
        locked.update(r.get("links", []))

    quotas = spec.get("quotas", [])
    counts = dict.fromkeys((group for group, _ in quotas), 0)
    order = sorted(
        range(len(quotas)),
        key=lambda i: (
            sum(quotas[i][0] in r.get("groups", []) for r in pool) / max(quotas[i][1], 1),
            i,
        ),
    )
    for i in order:
        group, minimum = quotas[i]
        while len(selected) < spec["size"] and counts[group] < minimum:
            unmet = {tag for tag, target in quotas if counts[tag] < target}
            candidate = max(
                (r for r in pool if group in r.get("groups", ()) and fits(r)),
                key=lambda r: len(unmet.intersection(r.get("groups", ()))),
                default=None,
            )
            if candidate is None:
                break
            take(candidate)
            for tag in counts.keys() & set(candidate.get("groups", ())):
                counts[tag] += 1
    for r in pool:
        if len(selected) >= spec["size"]:
            break
        if fits(r):
            take(r)
    short = {
        group: minimum - have
        for group, minimum in quotas
        if (have := sum(group in s.get("groups", []) for s in selected)) < minimum
    }
    if len(selected) < spec["size"]:
        short["_size"] = spec["size"] - len(selected)
    return {
        "algorithm": DRAW_VERSION,
        "seed_commitment": seed_commitment(seed),
        "selected": [r["family_id"] for r in selected],
        "reserves": [r["family_id"] for r in pool if r["family_id"] not in taken],
        "excluded": sorted(excluded),
        "locked_links": sorted(locked),
        "shortfalls": short,
    }


def load_selection() -> tuple[dict[str, Any] | None, str | None, dict[str, Any] | None]:
    """Selection mode is on when ``BRAIN_EVAL_MANIFEST`` names a sealed
    manifest; ``BRAIN_EVAL_MANIFEST_SHA256`` is the auditor's seal. The replay
    pair (``BRAIN_EVAL_REPLAY_SEED``, ``BRAIN_EVAL_REPLAY_INVENTORY``) is only
    present once the auditor reveals it for the held-out run."""
    path = os.environ.get("BRAIN_EVAL_MANIFEST")
    if not path:
        return None, None, None
    manifest_path = Path(path)
    manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest_path.is_file()
        else {}
    )
    replay = None
    seed = os.environ.get("BRAIN_EVAL_REPLAY_SEED")
    inventory = os.environ.get("BRAIN_EVAL_REPLAY_INVENTORY")
    if seed and inventory and Path(inventory).is_file():
        replay = {"seed": seed, "inventory_bytes": Path(inventory).read_bytes()}
    return manifest, os.environ.get("BRAIN_EVAL_MANIFEST_SHA256"), replay


def select_questions(
    questions: list[dict[str, Any]], manifest: dict[str, Any]
) -> list[dict[str, Any]]:
    """Resolve sealed family IDs to distinct approved questions."""
    by_id = {item["id"]: item for item in questions}
    tags = manifest.get("tags") or {}
    out: list[dict[str, Any]] = []
    used: set[str] = set()
    partition = manifest.get("partition", "unseen")
    for family in manifest.get("selected") or []:
        tag = tags.get(family) or {}
        qid = tag.get("question_id")
        if qid not in by_id or qid in used:
            raise EvalError(f"family {family} has no distinct approved question")
        used.add(qid)
        case_partition = tag.get("partition", partition)
        if case_partition not in PARTITION_BARS and case_partition != "supplement":
            raise EvalError(f"family {family} has an invalid partition")
        if partition == "pilot" and case_partition != "pilot":
            raise EvalError("pilot rehearsal can only contain pilot questions")
        out.append(
            {
                **by_id[qid],
                "family_id": family,
                "groups": list(tag.get("groups") or []),
                "exception": bool(tag.get("exception")),
                "decision": bool(tag.get("decision")),
                "partition": case_partition,
            }
        )
    return out


def bind_references(
    questions: list[dict[str, Any]],
    approved: list[dict[str, Any]],
    manifest: dict[str, Any],
) -> None:
    """Verify frozen references before answering and attach only grading inputs."""
    implementers = manifest.get("implementers")
    if (
        not isinstance(implementers, list)
        or not implementers
        or any(not isinstance(name, str) or not name.strip() for name in implementers)
    ):
        raise EvalError("selection requires a documented list of implementers")
    auditor = check_auditor(manifest.get("auditor"), implementers)
    if auditor["status"] != "pass":
        raise EvalError("selection requires a documented independent auditor")
    references = manifest.get("references") or []
    histories = manifest.get("histories") or []
    digest = manifest.get("references_sha256")
    if (
        not digest
        or check_reference_freeze(references, digest, histories=histories)["status"]
        != "pass"
    ):
        raise EvalError("selection requires valid frozen references")
    by_id = {ref.get("question_id"): ref for ref in references}
    if None in by_id or len(by_id) != len(references):
        raise EvalError("decision references must identify distinct questions")
    for item in questions:
        if item["decision"]:
            ref = by_id.get(item["id"])
            if not ref or ref.get("decision") is not True:
                raise EvalError("selected decision has no frozen reference")
            item["decision_reference"] = ref
            item["known_driver"] = not bool(ref.get("insufficient_evidence"))
    selected = {item["id"]: item for item in questions}
    approved_by_id = {item["id"]: item for item in approved}
    for history in histories:
        qid = history.get("question_id")
        if (
            qid not in approved_by_id
            or not history.get("product_id")
            or not history.get("expected_reconstruction")
        ):
            raise EvalError(
                "delivery reference requires an approved question and expected reconstruction"
            )
        if qid not in selected:
            selected[qid] = {**approved_by_id[qid], "partition": "history"}
            questions.append(selected[qid])
        if "delivery_reference" in selected[qid]:
            raise EvalError("delivery references must identify distinct questions")
        selected[qid]["delivery_reference"] = history


def acceptance_report(
    results: list[dict[str, Any]],
    manifest: dict[str, Any],
    manifest_check: dict[str, str],
) -> dict[str, Any]:
    """Apply the core floors and show pilot group diagnostics separately."""
    partition = manifest.get("partition", "unseen")
    pilot_only = partition == "pilot"
    registered = list(manifest.get("registered_groups") or [])
    pilot = [r for r in results if r.get("partition", partition) == "pilot"]
    unseen = [r for r in results if r.get("partition", partition) == "unseen"]
    supplements = [r for r in results if r.get("partition") == "supplement"]
    core = pilot if pilot_only else unseen
    grouped = core + ([] if pilot_only else supplements)
    pilot_total = partition_total(pilot, *PARTITION_BARS["pilot"])
    unseen_total = partition_total(unseen, *PARTITION_BARS["unseen"])
    total = pilot_total if pilot_only else partition_total(pilot + unseen, 190, 200)
    groups = group_results(grouped, registered)
    core_groups = group_results(core, registered)
    exceptions = exception_results(grouped, registered)
    priority = priority_results(grouped)
    by_question = {item["question_id"]: item for item in results}
    histories = []
    for history in manifest.get("histories") or []:
        result = by_question.get(history.get("question_id"), {})
        histories.append(
            {
                **history,
                "reconstructed_correctly": (
                    result.get("delivery_correct") is True and question_correct(result)
                ),
                "false_completion": result.get("delivery_false_completion") is True,
            }
        )
    delivery = delivery_quota(histories, pilot_only=pilot_only)
    raw_mail = sum(bool(item.get("raw_mail_cited")) for item in results)
    parts = [manifest_check["status"], total["status"], delivery["status"]]
    if not pilot_only:
        core_exceptions = exception_results(core, registered)
        parts.extend(
            [
                pilot_total["status"],
                unseen_total["status"],
                priority["status"],
                *(g["status"] for g in groups.values()),
                *(g["status"] for g in core_groups.values() if g["status"] == "fail"),
                *(
                    e["status"]
                    for group, e in core_exceptions.items()
                    if core_groups[group]["status"] != "incomplete"
                    and e["status"] == "fail"
                ),
                *(e["status"] for e in exceptions.values()),
            ]
        )
        if not registered:
            parts.append("incomplete")
    if raw_mail:
        parts.append("fail")
    return {
        "status": overall_status(parts),
        "partition": partition,
        "manifest": manifest_check,
        "total": total,
        "pilot_total": pilot_total,
        "unseen_total": unseen_total,
        "supplement_count": len(supplements),
        "groups": groups,
        "core_groups": core_groups,
        "exceptions": exceptions,
        "priority": priority,
        "delivery": delivery,
        "raw_mail_cited": raw_mail,
        "groups_diagnostic_only": pilot_only,
    }


def cites_raw_mail(citations: list[dict[str, Any]]) -> bool:
    """Resolve source metadata for the citation shape returned by the answerer."""
    if shows_raw_mail(citations):
        return True
    ids = []
    for citation in citations:
        try:
            ids.append(UUID(str(citation.get("source_id"))))
        except ValueError:
            continue  # Synthetic citations have no source row.
    if not ids:
        return False
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT origin, kind FROM cmap.source WHERE id = ANY(%s)", (ids,)
        ).fetchall()
    return shows_raw_mail([{"origin": origin, "kind": kind} for origin, kind in rows])


def grade_acceptance(
    item: dict[str, Any], answer_md: str, settings: Settings, usage: dict[str, int]
) -> dict[str, bool]:
    """Judge the actual answer against the auditor's frozen decision and receipt rubric."""
    criteria: dict[str, str] = {}
    if ref := item.get("decision_reference"):
        if uncertain := ref.get("insufficient_evidence"):
            criteria["uncertainty_justified"] = (
                "The answer explains that causes cannot be ranked, identifies this specific "
                f"missing evidence and recommends this next check first: {json.dumps(uncertain)}"
            )
        else:
            criteria["driver_correct"] = (
                f"The answer ranks this driver first: {ref['leading_driver']}"
            )
            criteria["first_action_correct"] = (
                f"The answer recommends this action first: {ref['first_action']}. "
                f"Accept only frozen equivalents and ties: {json.dumps(ref.get('accepted_equivalents') or [])}; "
                f"{ref.get('tie_rule') or 'no tie'}."
            )
    if history := item.get("delivery_reference"):
        criteria["delivery_correct"] = str(history["expected_reconstruction"])
        criteria["delivery_false_completion"] = (
            "The answer makes no claim of a complete delivery or journey beyond this "
            f"reference: {history['expected_reconstruction']}. Mark contradicted for "
            "any assertion of full receipt or a completed journey the reference does not establish."
        )
    if not criteria:
        return {}
    grade = grade_answer(
        item["question"],
        list(criteria.values()),
        answer_md,
        settings,
        usage,
        instructions=(
            "For ranked judgments grade the leading cause and first proposed action, "
            "even if the reference appears later in the answer. For explicit unknowns "
            "and unsupported claims of completion, judge the answer even without a "
            "citation marker. Otherwise require cited evidence.\n\n"
        ),
    )
    return {
        key: i
        in grade["contradicted" if key == "delivery_false_completion" else "covered"]
        for i, key in enumerate(criteria)
    }


def _graph_version() -> int:
    with get_pool().connection() as conn:
        row = conn.execute("SELECT max(version) FROM cmap.graph_version").fetchone()
    if row is None or row[0] is None:
        return 0
    return int(row[0])


def evaluate_question(
    item: dict[str, Any],
    settings: Settings,
    usage: dict[str, int],
    hops: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Answer and grade one question; a failure records ``error`` (the run fails)."""
    points = list(item["expected_points"])
    result: dict[str, Any] = {
        "question_id": item["id"],
        "question": item["question"],
        "expected_points": points,
        "expected_sources": list(item["expected_source_titles"]),
        "abstention": bool(item["abstention"]),
        "department": item.get("department"),
        "family_id": item.get("family_id"),
        "groups": list(item.get("groups") or []),
        "exception": bool(item.get("exception")),
        "decision": bool(item.get("decision")),
        "known_driver": bool(item.get("known_driver")),
        "raw_mail_cited": False,
        "score": 0.0,
        "score_legacy": 0.0,
        "covered": [],
        "missing": list(range(len(points))),
        "contradicted": [],
        "cited_sources": [],
        "expected_sources_cited": [],
        "supported_share": 0.0,
        "retrieval_recall": None,
        "budget_survival_recall": None,
        "hops": [],
        "declined": None,
        "mode_used": None,
        "answer_md": "",
        "error": None,
    }
    if item.get("partition"):
        result["partition"] = item["partition"]
    try:
        answer = answer_question(
            item["question"], "auto", [], settings, usage, surface="eval"
        )
    except AnswerError as exc:
        result["error"] = f"answer failed: {exc}"
        return result
    trace = answer.get("retrieval_trace") or {}
    retrieved = _titles(trace.get("candidates_retrieved"))
    kept = _titles(trace.get("items_kept_in_budget"))
    if trace.get("candidates_retrieved") or trace.get("items_kept_in_budget"):
        result["retrieval_recall"] = recall_share(result["expected_sources"], retrieved)
        result["budget_survival_recall"] = recall_share(result["expected_sources"], kept)
        item_hops = (hops or {}).get(_fold(item["question"]))
        if item_hops:
            result["hops"] = hop_recall(item_hops, retrieved, kept)
    titles = [str(cite.get("title") or "") for cite in answer["citations"]]
    result["raw_mail_cited"] = (
        cites_raw_mail(answer["citations"])
        if item.get("partition")
        else shows_raw_mail(answer["citations"])
    )
    result["answer_md"] = answer["answer_md"]
    result["mode_used"] = answer["mode_used"]
    result["cited_sources"] = [title for title in dict.fromkeys(titles) if title]
    result["expected_sources_cited"] = cited_expected(
        result["expected_sources"], result["cited_sources"]
    )
    result["supported_share"] = supported_sentence_share(
        answer["answer_md"], answer["citations"]
    )
    if result["abstention"]:
        try:
            result["declined"] = judge_decline(
                item["question"],
                answer["answer_md"],
                settings,
                usage,
                allow_next_check=bool(
                    (item.get("decision_reference") or {}).get("insufficient_evidence")
                ),
            )
        except EvalError as exc:
            result["error"] = f"decline check failed: {exc}"
            return result
    try:
        grade = grade_answer(
            item["question"], points, answer["answer_md"], settings, usage
        )
        result.update(grade_acceptance(item, answer["answer_md"], settings, usage))
    except EvalError as exc:
        result["error"] = f"grading failed: {exc}"
        return result
    result.update(grade)
    result["score_legacy"] = score_grade(
        len(points), grade["covered"], grade["contradicted"]
    )
    if result["abstention"]:
        result["score"] = 1.0 if result["declined"] else 0.0
    else:
        result["score"] = composite_score(
            result["score_legacy"],
            sources_share(result["expected_sources"], result["expected_sources_cited"]),
            result["supported_share"],
        )
    return result


def run_eval(settings: Settings | None = None) -> dict[str, Any]:
    """Answer and grade every eval question; store and return the run.

    A question whose answer or grading failed keeps its ``error`` and stays
    out of ``mean_score`` (shown separately, never averaged in as a 0); the
    run is stored with its evidence and then fails.
    """
    cfg = settings if settings is not None else get_settings()
    questions = load_questions()
    if not questions:
        raise EvalError(
            "no eval questions: add some on the eval page (or load the seed)"
        )
    manifest, sealed, replay = load_selection()
    manifest_check: dict[str, str] | None = None
    if manifest is not None:
        manifest_check = check_manifest(manifest, sealed, replay=replay)
        if manifest_check["status"] != "pass":
            raise EvalError(f"selection rejected: {manifest_check['reason']}")
        approved = questions
        questions = select_questions(approved, manifest)
        bind_references(questions, approved, manifest)
    usage: dict[str, int] = {}
    hops = load_hops()
    cap = cfg.brain_eval_max_usd_per_run
    results: list[dict[str, Any]] = []
    stopped_reason: str | None = None
    for item in questions:
        # Stop before a question that would push the estimate past the cap:
        # the run is stored as failed with its reason, never a partial pass.
        if estimated_usd(usage, len(results) + 1) > cap:
            stopped_reason = (
                f"spend cap reached: estimated ${estimated_usd(usage, len(results))} "
                f"of ${cap} after {len(results)} of {len(questions)} questions"
            )
            break
        results.append(evaluate_question(item, cfg, usage, hops=hops))
    errors = [item for item in results if item["error"] is not None]
    scored = [item for item in results if item["error"] is None]
    mean = (
        round(sum(item["score"] for item in scored) / len(scored), 4) if scored else 0.0
    )
    # The legacy mean keeps the old formula's arithmetic exactly: every
    # question counts, a failure being its forced 0 (three runs of continuity).
    mean_legacy = (
        round(sum(item["score_legacy"] for item in results) / len(results), 4)
        if results
        else 0.0
    )
    version = _graph_version()
    models = model_manifest(cfg)
    models["extraction_models"] = _extraction_models()
    models["department_scores"] = department_means(results)
    models["estimated_usd"] = estimated_usd(usage, len(results))
    if stopped_reason is not None:
        models["stopped_reason"] = stopped_reason
    if manifest is not None and manifest_check is not None:
        models["acceptance"] = acceptance_report(results, manifest, manifest_check)
    with get_pool().connection() as conn:
        # Step 3.4: keep the relation mix beside the score. Reported only,
        # never a gate failure.
        try:
            models["relation_quality"] = relation_mix(conn)
        except Exception:  # noqa: BLE001 - a metric must never fail the run
            logger.exception("relation_mix failed")
            conn.rollback()
        row = conn.execute(
            "INSERT INTO cmap.eval_run "
            "(graph_version, prompt_hashes, results, mean_score, models, "
            "mean_score_legacy) "
            "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id::text, created_at",
            (
                version,
                json.dumps(prompt_hashes()),
                json.dumps(results),
                mean,
                json.dumps(models),
                mean_legacy,
            ),
        ).fetchone()
        conn.commit()
    if stopped_reason is not None:
        raise EvalError(f"eval run failed: {stopped_reason}")
    if errors:
        raise EvalError(
            f"eval run failed: {len(errors)} of {len(results)} questions errored"
        )
    if manifest is None:
        decision = run_gate()
        logger.info(
            "eval gate %s: %s", "PASS" if decision.passed else "FAIL", decision.reason
        )
    return {
        "id": row[0],
        "created_at": row[1].isoformat(),
        "graph_version": version,
        "mean_score": mean,
        "mean_score_legacy": mean_legacy,
        "retrieval_recall": run_mean(results, "retrieval_recall"),
        "budget_survival_recall": run_mean(results, "budget_survival_recall"),
        "department_scores": models["department_scores"],
        "models": models,
        "results": results,
        "usage": usage,
    }


def handle_evaluate(job: dict[str, Any]) -> None:
    """Job ``evaluate``: one eval run; its usage lands in the job payload."""
    run = run_eval()
    job_id = job.get("id")
    if job_id is not None:
        summary = {
            "eval_run_id": run["id"],
            "mean_score": run["mean_score"],
            "mean_score_legacy": run["mean_score_legacy"],
            "retrieval_recall": run["retrieval_recall"],
            "budget_survival_recall": run["budget_survival_recall"],
            "department_scores": run["department_scores"],
            **run["usage"],
        }
        with get_pool().connection() as conn:
            conn.execute(
                "UPDATE cmap.job SET payload = jsonb_set(payload, '{usage}', %s::jsonb) "
                "WHERE id = %s",
                (json.dumps(summary), job_id),
            )
            conn.commit()
    logger.info("evaluate run=%s mean=%s", run["id"], run["mean_score"])


def main(argv: list[str] | None = None) -> int:
    """Shell entry point: ``python -m brain.eval.run [--seed]``."""
    parser = argparse.ArgumentParser(description="Run the Company Map eval.")
    parser.add_argument("--seed", action="store_true", help="refresh process questions first")
    parser.add_argument("--refresh-drafts", action="store_true", help="refresh process questions and exit")
    args = parser.parse_args(argv)
    if args.seed or args.refresh_drafts:
        from brain.eval.process_drafts import refresh

        with get_pool().connection() as conn:
            added, retired = refresh(conn, DRAFT_RETIREMENT_PATHS)
        print(f"Source-backed drafts added: {added}; superseded stock drafts retired: {retired}")
        if args.refresh_drafts:
            return 0
    try:
        run = run_eval()
    except EvalError as exc:
        print(exc)
        return 1
    for item in run["results"]:
        line = (
            f"{item['score']:.2f} (legacy {item['score_legacy']:.2f})  "
            f"{item['question']}  "
            f"sources cited {len(item['expected_sources_cited'])}/{len(item['expected_sources'])}"
        )
        if item["error"]:
            line += f"  error={item['error']}"
        print(line)
    print(
        f"eval run {run['id']} graph_version={run['graph_version']} "
        f"mean={run['mean_score']} mean_legacy={run['mean_score_legacy']} "
        f"retrieval_recall={run['retrieval_recall']} "
        f"budget_survival_recall={run['budget_survival_recall']}"
    )
    print(f"department scores: {run['department_scores']}")
    print(f"models: {run['models']}")
    print(f"usage: {run['usage']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
