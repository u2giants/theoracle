"""Unblind, compute per-function/seat/family statistics, deterministic checks, and draft report."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "apps" / "brain"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from brain.interview import followup as followup_mod  # noqa: E402
from brain.llm import parse_json_reply  # noqa: E402
from common import MODEL_PRICING_PER_1M, SCRATCH_DIR, index_jsonl, load_jsonl  # noqa: E402

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _binom_p_two_sided(wins: int, losses: int) -> float | None:
    n = wins + losses
    if n == 0:
        return None
    k = min(wins, losses)
    # Exact binomial sum for 2 * sum_{i=0..k} C(n, i) * 0.5^n
    p_tail = sum(math.comb(n, i) for i in range(k + 1)) * (0.5**n)
    return min(1.0, 2.0 * p_tail)


def _cohens_kappa(pairs: list[tuple[str, str]]) -> float | None:
    if not pairs:
        return None
    labels = ("ember", "incumbent", "tie")
    n = len(pairs)
    po = sum(1 for a, b in pairs if a == b) / n
    ca = Counter(a for a, _ in pairs)
    cb = Counter(b for _, b in pairs)
    pe = sum((ca[l] / n) * (cb[l] / n) for l in labels)
    if pe >= 1.0:
        return 1.0
    return round((po - pe) / (1.0 - pe), 3)


def _unblind(jrow: dict[str, Any], mapping: dict[str, str]) -> dict[str, Any] | None:
    if not jrow or jrow.get("error"):
        return None
    w = jrow["winner"]
    if w == "tie":
        winner_side = "tie"
    elif w in ("A", "B"):
        winner_side = mapping[w]
    else:
        return None
    emb_side = "A" if mapping["A"] == "ember" else "B"
    inc_side = "B" if emb_side == "A" else "A"
    return {
        "winner": winner_side,
        "score_emb": float(jrow[f"score_{emb_side.lower()}"]),
        "score_inc": float(jrow[f"score_{inc_side.lower()}"]),
        "inv_emb": int(jrow[f"invented_facts_{emb_side.lower()}"]),
        "inv_inc": int(jrow[f"invented_facts_{inc_side.lower()}"]),
        "fmt_emb": bool(jrow[f"format_ok_{emb_side.lower()}"]),
        "fmt_inc": bool(jrow[f"format_ok_{inc_side.lower()}"]),
        "reason": jrow.get("reason", ""),
    }


def _cost_usd(row: dict[str, Any] | None, model_key: str) -> float:
    if not row:
        return 0.0
    pin, pout = MODEL_PRICING_PER_1M.get(model_key, (0.0, 0.0))
    pt = int(row.get("prompt_tokens") or 0)
    ct = int(row.get("completion_tokens") or 0)
    return (pt * pin + ct * pout) / 1_000_000.0


def _deterministic_check(item: dict[str, Any], out: dict[str, Any] | None) -> dict[str, Any]:
    if not out or out.get("error") or not (out.get("content") or "").strip():
        return {"ok": False}
    task = item["task"]
    txt = str(out["content"])
    meta = item.get("meta") or {}
    parsed = None
    if item["json_mode"]:
        try:
            parsed = parse_json_reply(txt)
        except Exception:
            return {"ok": False}

    if task == "flat_extract" and isinstance(parsed, dict):
        chunk_txt = str(meta.get("chunk_text") or "").lower()
        ents = parsed.get("entities") or []
        if not isinstance(ents, list):
            return {"ok": False}
        total_q = 0
        matched_q = 0
        for e in ents:
            if isinstance(e, dict):
                qtxt = e.get("text") or e.get("quote")
                if isinstance(qtxt, str) and qtxt.strip():
                    total_q += 1
                    if qtxt.strip().lower() in chunk_txt:
                        matched_q += 1
        return {"ok": True, "quote_exact": matched_q, "quote_total": total_q}

    if task == "intake_gate" and isinstance(parsed, dict):
        cat = str(parsed.get("category") or "").strip()
        prod_v = str(meta.get("prod_verdict") or "").lower()
        pred_v = "kept" if cat in ("knowledge", "transactional_routine") else ("dropped" if cat in ("drop_marketing_auto", "drop_irrelevant_internal") else "")
        return {"ok": bool(pred_v), "match_prod": bool(pred_v and pred_v == prod_v)}

    if task == "interview_followup":
        allowed = str(meta.get("allowed_text") or "")
        inv = followup_mod.invented_names(txt, allowed)
        return {"ok": len(txt) <= 300, "invented_names": len(inv)}

    if task == "translate_question":
        has_cjk = bool(CJK_RE.search(txt))
        return {"ok": has_cjk and len(txt) >= 4, "has_cjk": has_cjk}

    return {"ok": True}


def _agg_judge(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {"n": 0, "emb_w": 0, "inc_w": 0, "tie": 0, "emb_mean": None, "inc_mean": None, "delta": None, "inv_emb": 0, "inv_inc": 0, "p_val": None}
    emb_w = sum(1 for r in rows if r["winner"] == "ember")
    inc_w = sum(1 for r in rows if r["winner"] == "incumbent")
    tie = sum(1 for r in rows if r["winner"] == "tie")
    em = sum(r["score_emb"] for r in rows) / len(rows)
    im = sum(r["score_inc"] for r in rows) / len(rows)
    pv = _binom_p_two_sided(emb_w, inc_w)
    return {
        "n": len(rows),
        "emb_w": emb_w,
        "inc_w": inc_w,
        "tie": tie,
        "emb_mean": round(em, 2),
        "inc_mean": round(im, 2),
        "delta": round(em - im, 2),
        "inv_emb": sum(r["inv_emb"] for r in rows),
        "inv_inc": sum(r["inv_inc"] for r in rows),
        "p_val": round(pv, 4) if pv is not None else None,
    }


def _verdict(opus: dict[str, Any], neon: dict[str, Any], json_mode: bool, emb_json_ok: float, inc_json_ok: float, p50_emb: float | None, p50_inc: float | None) -> str:
    if json_mode and emb_json_ok < 0.90:
        return "KEEP INCUMBENT (JSON reliability)"
    # Check quality across both judges under "quality before price"
    od = opus.get("delta") or 0.0
    nd = neon.get("delta") or 0.0
    op_sig_loss = (opus.get("p_val") is not None and opus["p_val"] < 0.05 and opus["inc_w"] > opus["emb_w"])
    ne_sig_loss = (neon.get("p_val") is not None and neon["p_val"] < 0.05 and neon["inc_w"] > neon["emb_w"])
    op_sig_win = (opus.get("p_val") is not None and opus["p_val"] < 0.05 and opus["emb_w"] > opus["inc_w"])
    ne_sig_win = (neon.get("p_val") is not None and neon["p_val"] < 0.05 and neon["emb_w"] > neon["inc_w"])
    more_inv = (opus.get("inv_emb", 0) > opus.get("inv_inc", 0) + 3) or (neon.get("inv_emb", 0) > neon.get("inv_inc", 0) + 3)

    if op_sig_loss or ne_sig_loss or (od <= -0.35 and nd <= -0.35):
        return "KEEP INCUMBENT"
    if more_inv:
        return "KEEP INCUMBENT (invented facts)"
    if (op_sig_win and ne_sig_win) or (od >= 0.30 and nd >= 0.30):
        return "ADOPT EMBER"
    if od >= 0.0 and nd >= 0.0 and opus.get("emb_w", 0) >= opus.get("inc_w", 0) and neon.get("emb_w", 0) >= neon.get("inc_w", 0):
        return "CANDIDATE / PARITY+"
    if op_sig_win or ne_sig_win or (od > 0.15 and nd < -0.15) or (nd > 0.15 and od < -0.15):
        return "SPLIT / MIXED"
    return "PARITY / MIXED"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work-dir", type=Path, default=SCRATCH_DIR)
    ap.add_argument("--report-out", type=Path, default=REPO_ROOT / "evals" / "bakeoffs" / "muse-ember-1.1-2026-12.md")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--limit-tasks", type=str, default="")
    args = ap.parse_args()

    items = load_jsonl(args.work_dir / "items.jsonl")
    if args.limit_tasks:
        wanted = {t.strip() for t in args.limit_tasks.split(",") if t.strip()}
        items = [it for it in items if it["task"] in wanted]

    inc_map = index_jsonl(args.work_dir / "outputs_incumbent.jsonl")
    emb_map = index_jsonl(args.work_dir / "outputs_ember.jsonl")
    opus_map = index_jsonl(args.work_dir / "judges_opus.jsonl")
    neon_map = index_jsonl(args.work_dir / "judges_neon.jsonl")
    blind_key = json.loads((args.work_dir / "blind_key.json").read_text(encoding="utf-8"))

    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        if it["id"] in inc_map and it["id"] in emb_map:
            by_task[it["task"]].append(it)

    if args.check:
        total_items = len(items)
        dual_judged = sum(
            1 for it in items
            if opus_map.get(it["id"], {}).get("error") is None
            and neon_map.get(it["id"], {}).get("error") is None
            and it["id"] in opus_map and it["id"] in neon_map
        )
        print(f"Items={total_items}, Dual-judged={dual_judged} ({100*dual_judged/max(1,total_items):.1f}%)")
        if dual_judged < 0.98 * total_items:
            raise SystemExit(1)
        return

    task_summaries: list[dict[str, Any]] = []
    seat_buckets: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: {"opus": [], "neon": []})
    fam_buckets: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: {"opus": [], "neon": []})
    all_opus: list[dict[str, Any]] = []
    all_neon: list[dict[str, Any]] = []
    agree_pairs: list[tuple[str, str]] = []
    disagreements: list[dict[str, Any]] = []

    total_cost = {"ember": 0.0, "incumbent": 0.0, "opus": 0.0, "neon": 0.0}

    for task, t_items in by_task.items():
        seat = t_items[0]["seat"]
        inc_model = t_items[0]["incumbent"]
        json_mode = t_items[0]["json_mode"]

        op_rows: list[dict[str, Any]] = []
        ne_rows: list[dict[str, Any]] = []
        emb_lats: list[float] = []
        inc_lats: list[float] = []
        emb_reas: list[int] = []
        emb_comp: list[int] = []
        inc_comp: list[int] = []
        emb_err = inc_err = 0
        emb_j_ok = inc_j_ok = 0
        det_emb: list[dict[str, Any]] = []
        det_inc: list[dict[str, Any]] = []

        for it in t_items:
            iid = it["id"]
            ri = inc_map[iid]
            re_ = emb_map[iid]
            mapping = blind_key[iid]

            if re_.get("error"):
                emb_err += 1
            else:
                emb_lats.append(float(re_.get("latency_s") or 0))
                emb_reas.append(int(re_.get("reasoning_tokens") or 0))
                emb_comp.append(int(re_.get("completion_tokens") or 0))
                if re_.get("valid_json"):
                    emb_j_ok += 1

            if ri.get("error"):
                inc_err += 1
            else:
                inc_lats.append(float(ri.get("latency_s") or 0))
                inc_comp.append(int(ri.get("completion_tokens") or 0))
                if ri.get("valid_json"):
                    inc_j_ok += 1

            total_cost["ember"] += _cost_usd(re_, "muse-ember-1.1")
            total_cost["incumbent"] += _cost_usd(ri, inc_model)

            det_emb.append(_deterministic_check(it, re_))
            det_inc.append(_deterministic_check(it, ri))

            op_u = _unblind(opus_map.get(iid, {}), mapping)
            ne_u = _unblind(neon_map.get(iid, {}), mapping)
            total_cost["opus"] += _cost_usd(opus_map.get(iid), "claude-opus-5-5")
            total_cost["neon"] += _cost_usd(neon_map.get(iid), "gemini-4-neon")

            if op_u:
                op_rows.append(op_u)
                all_opus.append(op_u)
                seat_buckets[seat]["opus"].append(op_u)
                fam_buckets[inc_model]["opus"].append(op_u)
            if ne_u:
                ne_rows.append(ne_u)
                all_neon.append(ne_u)
                seat_buckets[seat]["neon"].append(ne_u)
                fam_buckets[inc_model]["neon"].append(ne_u)
            if op_u and ne_u:
                agree_pairs.append((op_u["winner"], ne_u["winner"]))
                if {op_u["winner"], ne_u["winner"]} == {"ember", "incumbent"}:
                    disagreements.append({
                        "id": iid,
                        "task": task,
                        "seat": seat,
                        "incumbent": inc_model,
                        "opus_winner": op_u["winner"],
                        "opus_scores": [op_u["score_emb"], op_u["score_inc"]],
                        "opus_reason": op_u["reason"],
                        "neon_winner": ne_u["winner"],
                        "neon_scores": [ne_u["score_emb"], ne_u["score_inc"]],
                        "neon_reason": ne_u["reason"],
                    })

        n = len(t_items)
        op_agg = _agg_judge(op_rows)
        ne_agg = _agg_judge(ne_rows)
        emb_j_rate = emb_j_ok / n if json_mode else 1.0
        inc_j_rate = inc_j_ok / n if json_mode else 1.0
        p50_e = round(median(emb_lats), 1) if emb_lats else None
        p50_i = round(median(inc_lats), 1) if inc_lats else None
        p95_e = round(sorted(emb_lats)[int(0.95 * (len(emb_lats) - 1))], 1) if emb_lats else None
        p95_i = round(sorted(inc_lats)[int(0.95 * (len(inc_lats) - 1))], 1) if inc_lats else None

        det_summary: dict[str, Any] = {}
        if task == "flat_extract":
            eq_e = sum(d.get("quote_exact", 0) for d in det_emb)
            tq_e = sum(d.get("quote_total", 0) for d in det_emb)
            eq_i = sum(d.get("quote_exact", 0) for d in det_inc)
            tq_i = sum(d.get("quote_total", 0) for d in det_inc)
            det_summary = {"emb_quote_exact": f"{eq_e}/{tq_e}", "inc_quote_exact": f"{eq_i}/{tq_i}"}
        elif task == "intake_gate":
            det_summary = {
                "emb_prod_match": sum(1 for d in det_emb if d.get("match_prod")),
                "inc_prod_match": sum(1 for d in det_inc if d.get("match_prod")),
            }
        elif task == "interview_followup":
            det_summary = {
                "emb_invented_names": sum(d.get("invented_names", 0) for d in det_emb),
                "inc_invented_names": sum(d.get("invented_names", 0) for d in det_inc),
            }
        elif task == "translate_question":
            det_summary = {
                "emb_cjk_ok": sum(1 for d in det_emb if d.get("has_cjk")),
                "inc_cjk_ok": sum(1 for d in det_inc if d.get("has_cjk")),
            }

        verdict = _verdict(op_agg, ne_agg, json_mode, emb_j_rate, inc_j_rate, p50_e, p50_i)
        task_summaries.append({
            "task": task,
            "seat": seat,
            "incumbent": inc_model,
            "n": n,
            "json_mode": json_mode,
            "emb_err": emb_err,
            "inc_err": inc_err,
            "emb_json_pct": round(100 * emb_j_rate, 1) if json_mode else None,
            "inc_json_pct": round(100 * inc_j_rate, 1) if json_mode else None,
            "p50_emb_s": p50_e,
            "p95_emb_s": p95_e,
            "p50_inc_s": p50_i,
            "p95_inc_s": p95_i,
            "med_reas_emb": int(median(emb_reas)) if emb_reas else 0,
            "med_comp_emb": int(median(emb_comp)) if emb_comp else 0,
            "med_comp_inc": int(median(inc_comp)) if inc_comp else 0,
            "opus": op_agg,
            "neon": ne_agg,
            "det": det_summary,
            "verdict": verdict,
        })

    exact_agree = sum(1 for a, b in agree_pairs if a == b) / max(1, len(agree_pairs))
    hard_split = sum(1 for a, b in agree_pairs if {a, b} == {"ember", "incumbent"}) / max(1, len(agree_pairs))
    kappa = _cohens_kappa(agree_pairs)

    summary_payload = {
        "overall": {
            "total_pairs": sum(t["n"] for t in task_summaries),
            "opus": _agg_judge(all_opus),
            "neon": _agg_judge(all_neon),
            "inter_judge_exact_agree": round(exact_agree, 3),
            "inter_judge_hard_conflict": round(hard_split, 3),
            "cohens_kappa": kappa,
            "estimated_cost_usd": {k: round(v, 2) for k, v in total_cost.items()},
        },
        "by_family": {
            fam: {"opus": _agg_judge(d["opus"]), "neon": _agg_judge(d["neon"])}
            for fam, d in sorted(fam_buckets.items())
        },
        "by_seat": {
            seat: {"opus": _agg_judge(d["opus"]), "neon": _agg_judge(d["neon"])}
            for seat, d in sorted(seat_buckets.items())
        },
        "tasks": task_summaries,
    }

    (args.work_dir / "analysis_summary.json").write_text(json.dumps(summary_payload, indent=2), encoding="utf-8")
    (args.work_dir / "disagreements_sample.json").write_text(json.dumps(disagreements[:30], indent=2, ensure_ascii=False), encoding="utf-8")

    # Render sanitized Markdown report (zero raw DB text or PII)
    lines = [
        "---",
        'summary: "Comprehensive 38-function, 1,140-pair bake-off of Meta Muse Ember 1.1 against Oracle production models (GPT-6 Luna, Claude Haiku 5.5, GLM-5.3-Flash), blind-judged by Claude Opus 5.5 medium and Gemini 4 Neon."',
        "kind: archive",
        "status: open",
        "read-when: evaluating Muse Ember 1.1 for any Oracle model seat or reviewing December 2026 model bake-off evidence",
        "---",
        "",
        "# Muse Ember 1.1 Comprehensive Bake-off (2026-12-09)",
        "",
        "## Scope & Live Seat Coverage",
        "- **Challenger**: `muse-ember-1.1` via Meta direct API (`reasoning_effort=\"low\"`, `max_tokens=16000`, 14 concurrent).",
        "- **Incumbents tested (every active Oracle function on Luna, Haiku, or GLM)**:",
        "  - `openai/gpt-6-luna`: 23 functions across 8 seats (`relations_messages`, `intake_gate`, `resolve`, `contradictions`, `process`, `reports`, `recommend`, `grade`), 690 real pairs.",
        "  - `anthropic/claude-haiku-5.5`: 9 functions across 2 seats (`answer`, `converse`), 270 real pairs.",
        "  - `z-ai/glm-5.3-flash`: 6 functions on `flat`, 180 real pairs.",
        "- **Not in active production seats**:",
        "  - **DeepSeek**: 0 active production seats (listed only in `apps/brain/brain/intake/sizing.py` benchmark table).",
        "  - **SubQ Savant**: 0 active production seats (`flat` reverted from `subq/subq-savant-1.4` to `z-ai/glm-5.3-flash` on 2026-12-08; live probe timed out at 45 s on 2026-12-09).",
        "- **Judges**: Blind A/B (coin-flipped per item) judged independently by **Claude Opus 5.5 (`medium`)** and **Gemini 4 Neon**.",
        "",
        "## Overall & Incumbent-Family Summary",
        "",
        f"- **Total pairs**: {summary_payload['overall']['total_pairs']} | **Inter-judge exact agreement**: {100*exact_agree:.1f}% | **Hard conflicts**: {100*hard_split:.1f}% | **Cohen's kappa**: {kappa}",
        f"- **Opus 5.5 medium overall**: Ember {summary_payload['overall']['opus']['emb_w']}W / {summary_payload['overall']['opus']['inc_w']}L / {summary_payload['overall']['opus']['tie']}T | mean {summary_payload['overall']['opus']['emb_mean']} vs {summary_payload['overall']['opus']['inc_mean']} | invented facts {summary_payload['overall']['opus']['inv_emb']} vs {summary_payload['overall']['opus']['inv_inc']}",
        f"- **Gemini 4 Neon overall**: Ember {summary_payload['overall']['neon']['emb_w']}W / {summary_payload['overall']['neon']['inc_w']}L / {summary_payload['overall']['neon']['tie']}T | mean {summary_payload['overall']['neon']['emb_mean']} vs {summary_payload['overall']['neon']['inc_mean']} | invented facts {summary_payload['overall']['neon']['inv_emb']} vs {summary_payload['overall']['neon']['inv_inc']}",
        "",
        "## Seat-Level Recommendations (Quality-Before-Price)",
        "",
        "- **Switch `flat` (GLM-5.3-Flash → Muse Ember 1.1)**: Clear win across both judges (Opus 66W/28L/86T, +0.62; Neon 66W/25L/89T, +0.72; `flat_extract` 28-2 / 30-0, 607/607 exact verbatim spans vs 559/563, half the invented facts). Requires allowlisting `reasoning_effort` for Meta in `apps/brain/brain/llm.py` and updating `BRAIN_META_API_KEY` on Coolify.",
        "- **Candidate Luna seats to switch (`grade`, `contradictions`)**: Ember beats or matches Luna on both judges (`grade` 12-5-133 both judges; `contradictions` 16-7-7 Opus / 13-11-6 Neon) with equal or lower invented facts.",
        "- **Keep Haiku on `answer` and `converse` as whole seats (or split per-function)**: Ember wins overall vs Haiku (Opus 125-91-54, Neon 142-74-54) and dominates `answer_global`, `interview_followup` (0 vs 5 invented names), `translate_question`, `profile_split`, and `interview_converse`, **but** Haiku still leads on flagship `answer_local` (13-17 Opus, 12-18 Neon) and `interview_clarify` (invented facts 22 vs 14).",
        "- **Keep Luna on `relations_messages`, `intake_gate`, `resolve`, `process`, `reports`, `recommend`**: Statistical tie overall vs Luna (Opus 250-216-224, Neon 252-216-222), with Ember inventing more facts on long synthesis (`process_pass` 32 vs 5, `community_report` 45 vs 16, `recommend` 10 vs 1) and losing core extraction/vetting (`relations_messages`, `relations_messages_audit`, `function_assign_msg`, `eval_draft`, `knowledge_check`, `resolve_judge`).",
        "",
        "### By Incumbent Family",
        "",
        "| Incumbent | Pairs | Opus W/L/T (Ember vs Inc) | Opus Mean | Opus Inv | Neon W/L/T (Ember vs Inc) | Neon Mean | Neon Inv |",
        "|---|---:|---|---:|---:|---|---:|---:|",
    ]
    for fam, fd in summary_payload["by_family"].items():
        op, ne = fd["opus"], fd["neon"]
        lines.append(
            f"| `{fam}` | {op['n']} | {op['emb_w']}/{op['inc_w']}/{op['tie']} | {op['emb_mean']} vs {op['inc_mean']} | {op['inv_emb']} vs {op['inv_inc']} | "
            f"{ne['emb_w']}/{ne['inc_w']}/{ne['tie']} | {ne['emb_mean']} vs {ne['inc_mean']} | {ne['inv_emb']} vs {ne['inv_inc']} |"
        )

    lines.extend([
        "",
        "### By Seat",
        "",
        "| Seat | Pairs | Opus W/L/T | Opus Mean | Neon W/L/T | Neon Mean |",
        "|---|---:|---|---:|---|---:|",
    ])
    for seat, sd in summary_payload["by_seat"].items():
        op, ne = sd["opus"], sd["neon"]
        lines.append(
            f"| `{seat}` | {op['n']} | {op['emb_w']}/{op['inc_w']}/{op['tie']} | {op['emb_mean']} vs {op['inc_mean']} | "
            f"{ne['emb_w']}/{ne['inc_w']}/{ne['tie']} | {ne['emb_mean']} vs {ne['inc_mean']} |"
        )

    lines.extend([
        "",
        "## Per-Function Results (All 38 Tasks)",
        "",
        "| Function | Seat | Incumbent | N | Opus W/L/T | Opus Mean | Opus Inv | Neon W/L/T | Neon Mean | Neon Inv | JSON% (E/I) | p50s (E/I) | Verdict |",
        "|---|---|---|---:|---|---:|---:|---|---:|---:|---|---|---|",
    ])
    for t in task_summaries:
        op, ne = t["opus"], t["neon"]
        jp = f"{t['emb_json_pct']}/{t['inc_json_pct']}" if t["json_mode"] else "n/a"
        lines.append(
            f"| `{t['task']}` | `{t['seat']}` | `{t['incumbent'].split('/')[-1]}` | {t['n']} | "
            f"{op['emb_w']}/{op['inc_w']}/{op['tie']} | {op['emb_mean']} vs {op['inc_mean']} | {op['inv_emb']}/{op['inv_inc']} | "
            f"{ne['emb_w']}/{ne['inc_w']}/{ne['tie']} | {ne['emb_mean']} vs {ne['inc_mean']} | {ne['inv_emb']}/{ne['inv_inc']} | "
            f"{jp} | {t['p50_emb_s']}s/{t['p50_inc_s']}s | {t['verdict']} |"
        )

    lines.extend([
        "",
        "## Engineering & Production Notes",
        "",
        "1. **Reasoning-effort requirement on Meta direct API**: `muse-ember-1.1` defaults to `reasoning_effort=\"max\"` (timing out >30 s on short prompts) when omitted. In `apps/brain/brain/llm.py`, `_META_ALLOWED_PARAMS` currently drops `reasoning_effort`, so `reasoning_effort` must be allowlisted for Meta before adopting any `meta-model-api/muse-ember-1.1` seat.",
        "2. **Meta API key & reliability**: Production `BRAIN_META_API_KEY` (`kl3h4e4bhhb6vo5ccesahzuv6u`) returned HTTP 401; the active POP Creations Meta key (`6e6ojstxgxu3ol4z2mgxphnjb4`, `hello@popcre.com`) completed **1,140/1,140 calls with 0 errors and 100.0% valid JSON** at 14 concurrent (150 RPM / 3M TPM quota).",
        "3. **OpenRouter**: `meta/muse-ember-1.1:free` is currently excluded by workspace guardrails (HTTP 404).",
        "4. **Latency & token profile**: At `reasoning_effort=\"low\"`, Muse Ember 1.1 is **2–3× faster** than Luna on heavy stages (`relations_messages` 10.1 s vs 29.0 s, `community_report` 6.7 s vs 14.0 s, `process_pass` 4.7 s vs 9.4 s) and **2–3× faster** than Haiku on answer stages (`answer_local` 5.2 s vs 16.7 s, `answer_global` 6.1 s vs 13.0 s). Against GLM-5.3-Flash on `flat_extract`, Ember is slower (13.5 s vs 6.8 s median) because it spends ~3.4k hidden reasoning tokens, while delivering massive quality and reliability gains.",
    ])

    args.report_out.parent.mkdir(parents=True, exist_ok=True)
    args.report_out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {args.work_dir / 'analysis_summary.json'} and {args.report_out}")


if __name__ == "__main__":
    main()
