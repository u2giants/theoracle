"""Run incumbent models (Luna, Haiku, GLM) and challenger (Muse Ember 1.1) on items.jsonl.

Resumable: skips IDs that already succeeded in `outputs_incumbent.jsonl` / `outputs_ember.jsonl`.
All outputs stay in `SCRATCH_DIR` (never committed to Git).
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import random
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

META_URL = "https://api.meta.ai/v1/chat/completions"
OPENAI_URL = "https://api.openai.com/v1/chat/completions"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
GLM_URL = "https://api.z.ai/api/coding/paas/v4/chat/completions"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

_GLM_SEM = threading.BoundedSemaphore(6)
_WRITE_LOCK = threading.Lock()


def _http_post_json(
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    *,
    timeout: float = 180.0,
    max_retries: int = 4,
) -> tuple[dict[str, Any] | None, str | None, float]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    t0 = time.monotonic()
    last_err: str | None = None
    for attempt in range(max_retries + 1):
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **headers})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                parsed = json.loads(resp.read().decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("Response is not a JSON object")
            return parsed, None, time.monotonic() - t0
        except urllib.error.HTTPError as exc:
            raw_err = ""
            try:
                raw_err = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            last_err = f"HTTP {exc.code}: {raw_err}"
            retryable = exc.code in (429, 500, 502, 503, 504)
            if not retryable or attempt == max_retries:
                return None, last_err, time.monotonic() - t0
            ra = exc.headers.get("retry-after") if exc.headers else None
            try:
                wait = min(30.0, float(ra)) if ra else min(30.0, 2.0 * (2**attempt))
            except ValueError:
                wait = min(30.0, 2.0 * (2**attempt))
            time.sleep(wait * (0.7 + 0.6 * random.random()))
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {str(exc)[:250]}"
            if attempt == max_retries:
                return None, last_err, time.monotonic() - t0
            time.sleep(min(20.0, 1.5 * (2**attempt)))
    return None, last_err or "unknown error", time.monotonic() - t0


def _check_valid_json(content: str, json_mode: bool) -> bool | None:
    if not json_mode:
        return None
    if not content.strip():
        return False
    try:
        obj = parse_json_reply(content)
        return isinstance(obj, (dict, list))
    except ValueError:
        return False


def _extract_openai_fields(res: dict[str, Any]) -> tuple[str, dict[str, int]]:
    msg = (res.get("choices") or [{}])[0].get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):
        text = "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    elif isinstance(content, str):
        text = content
    else:
        text = ""
    u = res.get("usage") or {}
    comp_det = u.get("completion_tokens_details") or {}
    return text, {
        "prompt_tokens": int(u.get("prompt_tokens") or 0),
        "completion_tokens": int(u.get("completion_tokens") or 0),
        "reasoning_tokens": int(comp_det.get("reasoning_tokens") or 0),
    }


def call_ember(item: dict[str, Any], meta_key: str) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "muse-ember-1.1",
        "messages": item["messages"],
        "reasoning_effort": "low",
        "max_tokens": 16000,
    }
    if item["json_mode"]:
        body["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {meta_key}"}
    res, err, dt = _http_post_json(META_URL, headers, body, timeout=180.0)
    rescue_used = False
    if res is not None:
        text, usage = _extract_openai_fields(res)
        if not text.strip():
            rescue_used = True
            body2 = dict(body, max_tokens=24000)
            res2, err2, dt2 = _http_post_json(META_URL, headers, body2, timeout=180.0)
            dt += dt2
            if res2 is not None:
                text, usage = _extract_openai_fields(res2)
            elif err2:
                err = err2
    else:
        text, usage = "", {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0}
    if err is None and not text.strip():
        err = "empty_content"
    return {
        "id": item["id"],
        "task": item["task"],
        "model": "muse-ember-1.1",
        "provider": "meta",
        "content": text,
        "latency_s": round(dt, 3),
        **usage,
        "valid_json": _check_valid_json(text, item["json_mode"]),
        "empty_rescue_used": rescue_used,
        "error": err,
    }


def call_luna(item: dict[str, Any], openai_key: str) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "gpt-6-luna",
        "messages": item["messages"],
        "max_completion_tokens": 16000,
    }
    if item["task"] == "intake_gate":
        body["reasoning_effort"] = "low"
    if item["json_mode"]:
        body["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {openai_key}"}
    res, err, dt = _http_post_json(OPENAI_URL, headers, body, timeout=180.0)
    if res is not None:
        text, usage = _extract_openai_fields(res)
    else:
        text, usage = "", {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0}
    if err is None and not text.strip():
        err = "empty_content"
    return {
        "id": item["id"],
        "task": item["task"],
        "model": "openai/gpt-6-luna",
        "provider": "openai",
        "content": text,
        "latency_s": round(dt, 3),
        **usage,
        "valid_json": _check_valid_json(text, item["json_mode"]),
        "empty_rescue_used": False,
        "error": err,
    }


def call_haiku(item: dict[str, Any], anthropic_key: str) -> dict[str, Any]:
    sys_parts = [m["content"] for m in item["messages"] if m["role"] == "system"]
    user_msgs = [m for m in item["messages"] if m["role"] != "system"]
    body: dict[str, Any] = {
        "model": "claude-haiku-5-5",
        "max_tokens": 8192,
        "messages": user_msgs,
    }
    if sys_parts:
        body["system"] = "\n\n".join(sys_parts)
    headers = {"x-api-key": anthropic_key, "anthropic-version": "2023-06-01"}
    res, err, dt = _http_post_json(ANTHROPIC_URL, headers, body, timeout=180.0)
    text = ""
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0}
    if res is not None:
        blocks = res.get("content") or []
        text = "".join(str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        u = res.get("usage") or {}
        usage = {
            "prompt_tokens": int(u.get("input_tokens") or 0),
            "completion_tokens": int(u.get("output_tokens") or 0),
            "reasoning_tokens": int((u.get("output_tokens_details") or {}).get("thinking_tokens") or 0),
        }
    if err is None and not text.strip():
        err = "empty_content"
    return {
        "id": item["id"],
        "task": item["task"],
        "model": "anthropic/claude-haiku-5.5",
        "provider": "anthropic",
        "content": text,
        "latency_s": round(dt, 3),
        **usage,
        "valid_json": _check_valid_json(text, item["json_mode"]),
        "empty_rescue_used": False,
        "error": err,
    }


def call_glm(item: dict[str, Any], glm_key: str, or_key: str) -> dict[str, Any]:
    body_direct: dict[str, Any] = {
        "model": "glm-5.3-flash",
        "messages": item["messages"],
        "temperature": 0,
        "max_tokens": 8000,
        "reasoning_effort": "low",
    }
    if item["json_mode"]:
        body_direct["response_format"] = {"type": "json_object"}

    provider = "glm"
    text = ""
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0}
    err: str | None = None
    dt = 0.0

    acquired = _GLM_SEM.acquire(timeout=45.0)
    if acquired:
        try:
            res, err, dt = _http_post_json(
                GLM_URL, {"Authorization": f"Bearer {glm_key}"}, body_direct, timeout=120.0, max_retries=1
            )
            if res is not None:
                text, usage = _extract_openai_fields(res)
        finally:
            _GLM_SEM.release()
    else:
        err = "glm_slot_timeout"

    # Production fallback to OpenRouter z-ai/glm-5.3-flash on failure or empty content
    if err is not None or not text.strip():
        provider = "openrouter"
        body_or: dict[str, Any] = {
            "model": "z-ai/glm-5.3-flash",
            "messages": item["messages"],
            "temperature": 0,
            "max_tokens": 8000,
            "reasoning": {"effort": "low", "exclude": True},
            "provider": {"sort": "price"},
        }
        if item["json_mode"]:
            body_or["response_format"] = {"type": "json_object"}
        res2, err2, dt2 = _http_post_json(
            OPENROUTER_URL, {"Authorization": f"Bearer {or_key}"}, body_or, timeout=120.0, max_retries=3
        )
        dt += dt2
        if res2 is not None:
            text, usage = _extract_openai_fields(res2)
            err = None if text.strip() else "empty_content"
        else:
            err = err2

    return {
        "id": item["id"],
        "task": item["task"],
        "model": "z-ai/glm-5.3-flash",
        "provider": provider,
        "content": text,
        "latency_s": round(dt, 3),
        **usage,
        "valid_json": _check_valid_json(text, item["json_mode"]),
        "empty_rescue_used": False,
        "error": err,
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
    ap.add_argument("--out-dir", type=Path, default=SCRATCH_DIR)
    ap.add_argument("--limit-tasks", type=str, default="")
    ap.add_argument("--limit-per-task", type=int, default=0)
    ap.add_argument("--ember-workers", type=int, default=14)
    ap.add_argument("--incumbent-workers", type=int, default=20)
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

    out_inc = args.out_dir / "outputs_incumbent.jsonl"
    out_emb = args.out_dir / "outputs_ember.jsonl"

    done_inc = {k: v for k, v in index_jsonl(out_inc).items() if v.get("error") is None and str(v.get("content", "")).strip()}
    done_emb = {k: v for k, v in index_jsonl(out_emb).items() if v.get("error") is None and str(v.get("content", "")).strip()}

    todo_inc = [it for it in items if it["id"] not in done_inc]
    todo_emb = [it for it in items if it["id"] not in done_emb]
    print(f"Loaded {len(items)} items. Todo incumbent={len(todo_inc)}, ember={len(todo_emb)}", flush=True)

    meta_key = get_secret("meta_ember")
    oa_key = get_secret("openai_oracle")
    ant_key = get_secret("anthropic")
    glm_key = get_secret("glm")
    or_key = get_secret("openrouter")

    def run_inc(it: dict[str, Any]) -> dict[str, Any]:
        inc = it["incumbent"]
        if inc == "openai/gpt-6-luna":
            res = call_luna(it, oa_key)
        elif inc == "anthropic/claude-haiku-5.5":
            res = call_haiku(it, ant_key)
        elif inc == "z-ai/glm-5.3-flash":
            res = call_glm(it, glm_key, or_key)
        else:
            raise ValueError(f"Unknown incumbent {inc!r}")
        append_jsonl(out_inc, res)
        return res

    def run_emb(it: dict[str, Any]) -> dict[str, Any]:
        res = call_ember(it, meta_key)
        append_jsonl(out_emb, res)
        return res

    t_start = time.monotonic()
    with cf.ThreadPoolExecutor(max_workers=args.incumbent_workers) as pool_inc, cf.ThreadPoolExecutor(max_workers=args.ember_workers) as pool_emb:
        futs = []
        for it in todo_inc:
            futs.append(("inc", pool_inc.submit(run_inc, it)))
        for it in todo_emb:
            futs.append(("emb", pool_emb.submit(run_emb, it)))
        total = len(futs)
        ok_inc = err_inc = ok_emb = err_emb = 0
        for idx_f, (side, fut) in enumerate(futs, 1):
            r = fut.result()
            if side == "inc":
                if r.get("error"):
                    err_inc += 1
                else:
                    ok_inc += 1
            else:
                if r.get("error"):
                    err_emb += 1
                else:
                    ok_emb += 1
            if idx_f % 50 == 0 or idx_f == total:
                print(
                    f"[{idx_f}/{total}] {time.monotonic()-t_start:.1f}s | inc ok={ok_inc} err={err_inc} | emb ok={ok_emb} err={err_emb}",
                    flush=True,
                )

    inc_map = _rewrite_dedup(out_inc) if out_inc.exists() else {}
    emb_map = _rewrite_dedup(out_emb) if out_emb.exists() else {}
    print(
        f"Done in {time.monotonic()-t_start:.1f}s. Total stored: inc={len(inc_map)} (errs={sum(1 for v in inc_map.values() if v.get('error'))}), "
        f"emb={len(emb_map)} (errs={sum(1 for v in emb_map.values() if v.get('error'))})",
        flush=True,
    )


if __name__ == "__main__":
    main()
