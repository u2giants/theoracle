"""Blind dual-judge evaluation: Claude Opus 5.5 (medium) + Gemini 4 Neon.

Reads `items.jsonl`, `outputs_incumbent.jsonl`, and `outputs_ember.jsonl` from `SCRATCH_DIR`,
creates/loads `blind_key.json`, and writes resumable `judges_opus.jsonl` and `judges_neon.jsonl`.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import random
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "apps" / "brain"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from brain.llm import parse_json_reply  # noqa: E402
from common import SCRATCH_DIR, get_secret, index_jsonl, load_jsonl  # noqa: E402

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
STRAITLY_URL = "https://api.straitly.ai/v1/chat/completions"
GOOGLE_AI_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-4-neon:generateContent"

_WRITE_LOCK = threading.Lock()
SEED = 20261209

JUDGE_INSTRUCTIONS = """You are an expert evaluator judging two anonymized model outputs (Output A and Output B) for a real production task in POP Creations' "The Oracle" Company Map system.

Evaluate strictly against the ORIGINAL PROMPT and the TASK RUBRIC:
1. Grounding & zero invented facts: Count concrete invented facts (claims, names, dates, quotes, numbers, IDs, or steps NOT supported by the input prompt). Any invented fact is a serious penalty.
2. Completeness & recall: Did the output capture everything requested?
3. Format & schema compliance: If JSON was requested, is it valid JSON with the exact expected keys/types and verbatim quotes/IDs where required? If prose/translation was requested, does it follow length, language, and constraint rules?
4. Business accuracy & usefulness for POP Creations.

Return ONLY a valid JSON object matching this exact schema:
{
  "winner": "A" | "B" | "tie",
  "score_a": <integer 1-10>,
  "score_b": <integer 1-10>,
  "invented_facts_a": <integer >= 0>,
  "invented_facts_b": <integer >= 0>,
  "format_ok_a": <true|false>,
  "format_ok_b": <true|false>,
  "reason": "<1-2 concise sentences citing concrete differences>"
}"""


def _clip(text: str, head: int, tail: int) -> str:
    if len(text) <= head + tail + 80:
        return text
    return text[:head] + "\n\n...[TRUNCATED FOR JUDGE CONTEXT]...\n\n" + text[-tail:]


def build_judge_prompt(item: dict[str, Any], out_a: str, out_b: str) -> str:
    raw_msgs = "\n\n".join(f"[{m['role'].upper()}]\n{m['content']}" for m in item["messages"])
    clipped_prompt = _clip(raw_msgs, 12000, 6000)
    clipped_a = _clip(out_a or "[EMPTY]", 9000, 5000)
    clipped_b = _clip(out_b or "[EMPTY]", 9000, 5000)
    return (
        f"{JUDGE_INSTRUCTIONS}\n\n"
        f"TASK: {item['task']} (json_required={item['json_mode']})\n"
        f"TASK RUBRIC: {item['rubric']}\n\n"
        f"=== ORIGINAL PROMPT ===\n{clipped_prompt}\n\n"
        f"=== OUTPUT A ===\n{clipped_a}\n\n"
        f"=== OUTPUT B ===\n{clipped_b}\n"
    )


def _normalize_judgment(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("Judgment is not a dict")
    w = str(raw.get("winner") or "").strip().upper()
    if w not in ("A", "B", "TIE"):
        raise ValueError(f"Invalid winner: {w!r}")
    winner = "tie" if w == "TIE" else w
    sa = float(raw["score_a"])
    sb = float(raw["score_b"])
    ifa = int(raw.get("invented_facts_a") or 0)
    ifb = int(raw.get("invented_facts_b") or 0)
    fa = bool(raw.get("format_ok_a", True))
    fb = bool(raw.get("format_ok_b", True))
    reason = str(raw.get("reason") or "").strip()[:500]
    return {
        "winner": winner,
        "score_a": sa,
        "score_b": sb,
        "invented_facts_a": max(0, ifa),
        "invented_facts_b": max(0, ifb),
        "format_ok_a": fa,
        "format_ok_b": fb,
        "reason": reason,
    }


def _http_post(url: str, headers: dict[str, str], body: dict[str, Any], timeout: float = 120.0, max_retries: int = 3) -> tuple[dict[str, Any] | None, str | None, float]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    t0 = time.monotonic()
    last_err: str | None = None
    for attempt in range(max_retries + 1):
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **headers})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8")), None, time.monotonic() - t0
        except urllib.error.HTTPError as exc:
            raw_err = ""
            try:
                raw_err = exc.read().decode("utf-8", errors="replace")[:280]
            except Exception:
                pass
            last_err = f"HTTP {exc.code}: {raw_err}"
            if exc.code not in (429, 500, 502, 503, 504) or attempt == max_retries:
                return None, last_err, time.monotonic() - t0
            time.sleep(min(25.0, 2.0 * (2**attempt)) * (0.7 + 0.6 * random.random()))
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {str(exc)[:220]}"
            if attempt == max_retries:
                return None, last_err, time.monotonic() - t0
            time.sleep(min(15.0, 1.5 * (2**attempt)))
    return None, last_err or "unknown", time.monotonic() - t0


def judge_opus_cli(item_id: str, task: str, prompt: str) -> dict[str, Any]:
    claude_bin = shutil.which("claude") or "claude"
    t0 = time.monotonic()
    last_err: str | None = None
    for attempt in range(2):
        cur_prompt = prompt if attempt == 0 else (
            prompt + "\n\nIMPORTANT: Return ONLY the raw valid JSON object matching the schema above."
        )
        try:
            proc = subprocess.run(
                [
                    claude_bin,
                    "-p",
                    "--model",
                    "claude-opus-5-5",
                    "--effort",
                    "medium",
                    "--output-format",
                    "text",
                    "--tools",
                    "",
                ],
                input=cur_prompt,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=180,
            )
            if proc.returncode != 0:
                last_err = f"cli_rc={proc.returncode}: {(proc.stderr or proc.stdout)[:240]}"
                time.sleep(2.0)
                continue
            verdict = _normalize_judgment(parse_json_reply(proc.stdout or ""))
            return {
                "id": item_id,
                "task": task,
                "judge": "opus-5.5-medium",
                "provider": "claude_cli",
                **verdict,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "latency_s": round(time.monotonic() - t0, 3),
                "error": None,
            }
        except Exception as exc:  # noqa: BLE001
            last_err = f"cli_err: {str(exc)[:220]}"
            time.sleep(2.0)
    return {
        "id": item_id,
        "task": task,
        "judge": "opus-5.5-medium",
        "provider": "claude_cli",
        "error": last_err or "failed",
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "latency_s": round(time.monotonic() - t0, 3),
    }


def judge_opus(item_id: str, task: str, prompt: str, ant_key: str, *, via_cli: bool = False) -> dict[str, Any]:
    if via_cli:
        return judge_opus_cli(item_id, task, prompt)
    body = {
        "model": "claude-opus-5-5",
        "max_tokens": 4096,
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": "medium"},
        "messages": [{"role": "user", "content": prompt}],
    }
    headers = {"x-api-key": ant_key, "anthropic-version": "2023-06-01"}
    total_dt = 0.0
    in_tok = out_tok = 0
    last_err: str | None = None
    for attempt in range(2):
        res, err, dt = _http_post(ANTHROPIC_URL, headers, body, timeout=150.0)
        total_dt += dt
        if res is None:
            last_err = err
            continue
        u = res.get("usage") or {}
        in_tok += int(u.get("input_tokens") or 0)
        out_tok += int(u.get("output_tokens") or 0)
        blocks = res.get("content") or []
        txt = "".join(str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        try:
            verdict = _normalize_judgment(parse_json_reply(txt))
            return {
                "id": item_id,
                "task": task,
                "judge": "opus-5.5-medium",
                **verdict,
                "prompt_tokens": in_tok,
                "completion_tokens": out_tok,
                "latency_s": round(total_dt, 3),
                "error": None,
            }
        except Exception as exc:  # noqa: BLE001
            last_err = f"parse_err: {exc}"
    return {
        "id": item_id,
        "task": task,
        "judge": "opus-5.5-medium",
        "error": last_err or "failed",
        "prompt_tokens": in_tok,
        "completion_tokens": out_tok,
        "latency_s": round(total_dt, 3),
    }


def judge_neon(item_id: str, task: str, prompt: str, straitly_key: str, google_key: str, *, google_only: bool = False) -> dict[str, Any]:
    total_dt = 0.0
    in_tok = out_tok = 0
    last_err: str | None = None
    provider = "straitly"

    if not google_only:
        body_st = {
            "model": "gemini-4-neon",
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"},
            "reasoning_effort": "medium",
            "max_tokens": 8192,
        }
        for attempt in range(2):
            res, err, dt = _http_post(STRAITLY_URL, {"Authorization": f"Bearer {straitly_key}"}, body_st, timeout=120.0, max_retries=2)
            total_dt += dt
            if res is not None:
                u = res.get("usage") or {}
                in_tok += int(u.get("prompt_tokens") or 0)
                out_tok += int(u.get("completion_tokens") or 0)
                txt = str(((res.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
                try:
                    verdict = _normalize_judgment(parse_json_reply(txt))
                    return {
                        "id": item_id,
                        "task": task,
                        "judge": "gemini-4-neon",
                        "provider": provider,
                        **verdict,
                        "prompt_tokens": in_tok,
                        "completion_tokens": out_tok,
                        "latency_s": round(total_dt, 3),
                        "error": None,
                    }
                except Exception as exc:  # noqa: BLE001
                    last_err = f"parse_err: {exc}"
            else:
                last_err = err
                break

    # Fallback to Google AI direct gemini-4-neon (thinkingLevel=MEDIUM)
    provider = "google_ai"
    for g_attempt in range(2):
        g_prompt = prompt if g_attempt == 0 else (
            prompt + "\n\nIMPORTANT: Return ONLY one valid JSON object matching the exact schema."
        )
        body_g = {
            "contents": [{"parts": [{"text": g_prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "maxOutputTokens": 8192,
                "thinkingConfig": {"thinkingLevel": "MEDIUM" if g_attempt == 0 else "LOW"},
            },
        }
        res_g, err_g, dt_g = _http_post(f"{GOOGLE_AI_URL}?key={google_key}", {}, body_g, timeout=120.0, max_retries=2)
        total_dt += dt_g
        if res_g is not None:
            try:
                parts = res_g["candidates"][0]["content"]["parts"]
                txt = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
                verdict = _normalize_judgment(parse_json_reply(txt))
                um = res_g.get("usageMetadata") or {}
                in_tok += int(um.get("promptTokenCount") or 0)
                out_tok += int(um.get("candidatesTokenCount") or 0)
                return {
                    "id": item_id,
                    "task": task,
                    "judge": "gemini-4-neon",
                    "provider": provider,
                    **verdict,
                    "prompt_tokens": in_tok,
                    "completion_tokens": out_tok,
                    "latency_s": round(total_dt, 3),
                    "error": None,
                }
            except Exception as exc:  # noqa: BLE001
                last_err = f"google_parse_err: {exc}"
        elif err_g:
            last_err = f"{last_err} | google: {err_g}"

    return {
        "id": item_id,
        "task": task,
        "judge": "gemini-4-neon",
        "provider": provider,
        "error": last_err or "failed",
        "prompt_tokens": in_tok,
        "completion_tokens": out_tok,
        "latency_s": round(total_dt, 3),
    }


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    line = json.dumps(row, ensure_ascii=False) + "\n"
    with _WRITE_LOCK:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line)


def _rewrite_dedup(path: Path) -> dict[str, dict[str, Any]]:
    idx = index_jsonl(path)
    with path.open("w", encoding="utf-8") as fh:
        for row in idx.values():
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return idx


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--items", type=Path, default=SCRATCH_DIR / "items.jsonl")
    ap.add_argument("--work-dir", type=Path, default=SCRATCH_DIR)
    ap.add_argument("--limit-tasks", type=str, default="")
    ap.add_argument("--limit-per-task", type=int, default=0)
    ap.add_argument("--opus-workers", type=int, default=16)
    ap.add_argument("--neon-workers", type=int, default=10)
    ap.add_argument("--opus-via-cli", action="store_true")
    ap.add_argument("--neon-google-only", action="store_true")
    args = ap.parse_args()

    items = load_jsonl(args.items)
    if args.limit_tasks:
        wanted = {t.strip() for t in args.limit_tasks.split(",") if t.strip()}
        items = [it for it in items if it["task"] in wanted]
    if args.limit_per_task > 0:
        counts: dict[str, int] = {}
        sliced = []
        for it in items:
            c = counts.get(it["task"], 0)
            if c < args.limit_per_task:
                sliced.append(it)
                counts[it["task"]] = c + 1
        items = sliced

    inc_map = index_jsonl(args.work_dir / "outputs_incumbent.jsonl")
    emb_map = index_jsonl(args.work_dir / "outputs_ember.jsonl")

    blind_path = args.work_dir / "blind_key.json"
    if blind_path.exists():
        blind_key = json.loads(blind_path.read_text(encoding="utf-8"))
    else:
        blind_key = {}
    rng = random.Random(SEED)
    for it in items:
        if it["id"] not in blind_key:
            if rng.random() < 0.5:
                blind_key[it["id"]] = {"A": "ember", "B": "incumbent"}
            else:
                blind_key[it["id"]] = {"A": "incumbent", "B": "ember"}
    blind_path.write_text(json.dumps(blind_key, indent=2), encoding="utf-8")

    opus_path = args.work_dir / "judges_opus.jsonl"
    neon_path = args.work_dir / "judges_neon.jsonl"
    done_opus = {k for k, v in index_jsonl(opus_path).items() if v.get("error") is None}
    done_neon = {k for k, v in index_jsonl(neon_path).items() if v.get("error") is None}

    pairs: list[tuple[dict[str, Any], str]] = []
    for it in items:
        iid = it["id"]
        ri = inc_map.get(iid)
        re_ = emb_map.get(iid)
        if not ri or not re_:
            continue
        # Only judge if at least one candidate produced output (if one errored, pass [ERROR] marker)
        inc_txt = ri.get("content") or f"[ERROR: {ri.get('error')}]"
        emb_txt = re_.get("content") or f"[ERROR: {re_.get('error')}]"
        mapping = blind_key[iid]
        out_a = emb_txt if mapping["A"] == "ember" else inc_txt
        out_b = emb_txt if mapping["B"] == "ember" else inc_txt
        pairs.append((it, build_judge_prompt(it, out_a, out_b)))

    todo_opus = [(it, p) for it, p in pairs if it["id"] not in done_opus]
    todo_neon = [(it, p) for it, p in pairs if it["id"] not in done_neon]
    print(f"Pairs ready={len(pairs)}. Todo opus={len(todo_opus)}, neon={len(todo_neon)}", flush=True)

    ant_key = get_secret("anthropic")
    st_key = get_secret("straitly")
    g_key = get_secret("google_ai")

    def run_op(it: dict[str, Any], prompt: str) -> dict[str, Any]:
        r = judge_opus(it["id"], it["task"], prompt, ant_key, via_cli=args.opus_via_cli)
        append_jsonl(opus_path, r)
        return r

    def run_ne(it: dict[str, Any], prompt: str) -> dict[str, Any]:
        r = judge_neon(it["id"], it["task"], prompt, st_key, g_key, google_only=args.neon_google_only)
        append_jsonl(neon_path, r)
        return r

    t0 = time.monotonic()
    with cf.ThreadPoolExecutor(max_workers=args.opus_workers) as p_op, cf.ThreadPoolExecutor(max_workers=args.neon_workers) as p_ne:
        futs = [("opus", p_op.submit(run_op, it, p)) for it, p in todo_opus] + [
            ("neon", p_ne.submit(run_ne, it, p)) for it, p in todo_neon
        ]
        total = len(futs)
        ok_o = err_o = ok_n = err_n = 0
        for idx_f, (jname, fut) in enumerate(futs, 1):
            r = fut.result()
            if jname == "opus":
                if r.get("error"):
                    err_o += 1
                else:
                    ok_o += 1
            else:
                if r.get("error"):
                    err_n += 1
                else:
                    ok_n += 1
            if idx_f % 50 == 0 or idx_f == total:
                print(
                    f"[{idx_f}/{total}] {time.monotonic()-t0:.1f}s | opus ok={ok_o} err={err_o} | neon ok={ok_n} err={err_n}",
                    flush=True,
                )

    op_map = _rewrite_dedup(opus_path) if opus_path.exists() else {}
    ne_map = _rewrite_dedup(neon_path) if neon_path.exists() else {}
    print(
        f"Judges done in {time.monotonic()-t0:.1f}s. Opus ok={sum(1 for v in op_map.values() if not v.get('error'))}/{len(op_map)}, "
        f"Neon ok={sum(1 for v in ne_map.values() if not v.get('error'))}/{len(ne_map)}",
        flush=True,
    )


if __name__ == "__main__":
    main()
