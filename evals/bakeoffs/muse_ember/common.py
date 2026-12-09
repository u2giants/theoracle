"""Shared configuration, 1Password secret loading, and DB helpers for the Muse Ember 1.1 bake-off."""

from __future__ import annotations

import json
import os
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

REPO_ROOT = Path(__file__).resolve().parents[3]
BRAIN_DIR = REPO_ROOT / "apps" / "brain"
PROMPTS_DIR = BRAIN_DIR / "brain" / "prompts"

SCRATCH_DIR = Path(
    r"C:\Users\ahazan\.gemini\antigravity\brain\f5848e93-dca1-459e-89d3-808fc6046b66\scratch\muse-ember-bakeoff"
)

VAULT = "vibe_coding"

# 1Password item IDs + field labels (never printed or persisted to disk).
OP_REFS = {
    "db_pooler": ("qcuyabwseaptvuzvtjejffi2ou", "oracle_session_pooler"),
    "meta_ember": ("6e6ojstxgxu3ol4z2mgxphnjb4", "credential"),
    "openai_oracle": ("3onekcbg3dxnazpnt36d4yzfcq", "openai_chatGPT_Oracle"),
    "anthropic": ("5uq6z66ibusmypkvnl276ta22e", "Anthropic Claude API for shared-db"),
    "glm": ("vvfofkw3vh3sc2of32yjfta2hm", "credential"),
    "openrouter": ("62ieeyycs4ierflalbbbt5pq5i", "OPENROUTER_API_KEY"),
    "straitly": ("pwgjqcigt4mzv7lzmom2ocvrki", "api key for Oracle"),
    "google_ai": ("3onekcbg3dxnazpnt36d4yzfcq", "gemini"),
}

# Verified pricing in USD per 1M tokens (OpenRouter / direct provider published rates 2026-12-09).
MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "muse-ember-1.1": (0.10, 0.50),          # Meta Ember family ($0.10 / $0.50 per 1M; OR :free also exists)
    "openai/gpt-6-luna": (0.10, 0.50),       # OpenAI GPT-6 Luna
    "anthropic/claude-haiku-5.5": (0.10, 0.50),
    "z-ai/glm-5.3-flash": (0.042, 0.184),
    "claude-opus-5-5": (4.00, 20.00),
    "gemini-4-neon": (3.00, 15.00),
}


@lru_cache(maxsize=None)
def op_field(item_id: str, label: str) -> str:
    """Read a single field value from 1Password without echoing it."""
    raw = subprocess.check_output(
        ["op", "item", "get", item_id, "--vault", VAULT, "--format", "json"],
        text=True,
        encoding="utf-8",
    )
    item = json.loads(raw)
    for field in item.get("fields", []):
        if field.get("label") == label and field.get("value"):
            return str(field["value"]).strip()
    raise RuntimeError(f"1Password field {label!r} not found in item {item_id}")


def get_secret(name: str) -> str:
    item_id, label = OP_REFS[name]
    return op_field(item_id, label)


def connect_readonly() -> psycopg.Connection[Any]:
    """Open a strictly read-only connection to production Postgres."""
    dsn = os.environ.get("BAKEOFF_READONLY_DB") or get_secret("db_pooler")
    conn = psycopg.connect(dsn, row_factory=dict_row)
    conn.autocommit = True
    conn.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
    conn.autocommit = False
    conn.execute("SET TRANSACTION READ ONLY")
    return conn


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def index_jsonl(path: Path, key: str = "id") -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in load_jsonl(path):
        k = row.get(key)
        if k is not None:
            out[str(k)] = row
    return out
