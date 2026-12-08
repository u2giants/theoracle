"""Send one prompt to SubQ Savant and print the answer (free-week helper).

Usage (key from 1Password, never as an argument):
    op run --env-file=<(echo 'SQ=op://vibe_coding/<subq item id>/credential') -- \
        python evals/bakeoffs/subq/ask.py prompt.txt [--json] [--effort low|medium|high]
Prompt comes from the file, or stdin when the file is "-". Latency and token
usage go to stderr so they can be copied into the feedback log.
"""
import argparse
import random
import json
import os
import sys
import time
import urllib.error
import urllib.request

p = argparse.ArgumentParser()
p.add_argument("prompt_file")
p.add_argument("--json", action="store_true", help="ask for a JSON object reply")
p.add_argument("--effort", default="low", choices=("low", "medium", "high"))
p.add_argument("--max-tokens", type=int, default=16000)
a = p.parse_args()
prompt = sys.stdin.read() if a.prompt_file == "-" else open(a.prompt_file, encoding="utf-8").read()
body = {
    "model": "subq-savant-1.4",
    "messages": [{"role": "user", "content": prompt}],
    "reasoning_effort": a.effort,
    "max_tokens": a.max_tokens,
}  # Savant rejects any temperature but 1, so none is sent.
if a.json:
    body["response_format"] = {"type": "json_object"}
req = urllib.request.Request(
    "https://api.subq.ai/v1/chat/completions",
    json.dumps(body).encode(),
    {"Authorization": f"Bearer {os.environ['SQ']}", "Content-Type": "application/json"},
)
started = time.time()
for attempt in range(12):  # about 10 minutes of waiting for a free slot
    try:
        with urllib.request.urlopen(req, timeout=900) as resp:
            data = json.load(resp)
        break
    except urllib.error.HTTPError as exc:
        if exc.code != 429 or attempt == 11:
            sys.exit(f"SubQ HTTP {exc.code}: {exc.read()[:300]!r}")
        time.sleep(min(90, 10 * (attempt + 1)) * (0.5 + random.random()))  # no Retry-After
print(data["choices"][0]["message"].get("content") or "")
print(f"[subq] {time.time() - started:.1f}s usage={json.dumps(data.get('usage'))}", file=sys.stderr)
