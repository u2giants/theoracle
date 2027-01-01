---
summary: "Harder 12-document, 60-field standard vision stress test (Batch 10) resolving the 3-way tie on ops_vision_standard (#3358)."
kind: decision
status: current
read-when: choosing or changing the Oracle v4 standard vision model (ops_vision_standard)
---

# Oracle v4 hard standard vision stress test — 12 dense scanned tables × 60 fields (2027-01-01)

Date (EST) · 2027-01-01. Follow-up tie-breaker stress test requested by Albert Hazan in chat (2027-01-01 10:41 AM EST) to separate the three models that tied at 100%/100% on the initial 3-image run ([2027-01-01-oracle-v4-full-slate-vision-embeddings.md](2027-01-01-oracle-v4-full-slate-vision-embeddings.md)), tracking [#3358](https://github.com/u2giants/theoracle/issues/3358) (parent [#3324](https://github.com/u2giants/theoracle/issues/3324)).

## Decision

- **Winner (`ops_vision_standard`):** **`meta/muse-ember-1.1` (OpenRouter, `low`)** — **60/60 on both passes (100.0% / 100.0%)**, 0 errors, 1.484 s p50, 2.203 s p95, **$0.2726 per 1,000**. It is the only model on the owner-locked standard-vision slate with zero field errors across all 120 dense, tilted, low-contrast field reads.
- **Backup #1:** **`mistralai/mistral-5-flash` (OpenRouter, `low`)** — 59/60 on both passes (98.3% / 98.3%), 0 errors, 1.703 s p50, $0.4256 per 1,000.
- **Backup #2 (budget / fallback):** **`xiaomi/mimo-v2.6-flash` (OpenRouter, `low`)** — 58/60 on both passes (96.7% / 96.7%), 0 errors, slower at 4.320 s p50 (14.453 s p95), $0.1066 per 1,000.
- **Demoted from #1:** **`google/gemma-4-31b-it`** dropped from 100% on clean sheets to **56/60 and 58/60 (93.3% / 96.7%)** on tilted, noisy scanned tables (0.914 s p50, $0.0657/1k). Under the standing **quality-before-price** rule, Gemma cannot stay primary over Muse Ember 1.1.
- **Rejected / unstable:** **`z-ai/glm-5.3-flash` (`low`)** fluctuated sharply across identical passes (**59/60 → 51/60**, 98.3% → 85.0%). **`deepseek/deepseek-v4.1-flash-1214` (cheapest fp8)** hit 95.0% / 96.7%. **`meta-llama/muse-spark-1.3-contributor` (Straitly)** returned **HTTP 502 upstream unavailable on all 24 calls** (untested, not ready for production).
- **What must change to adopt:** Update `ops_vision_standard` in POP Admin from `google/gemma-4-31b-it` to `meta/muse-ember-1.1` (primary) and `mistralai/mistral-5-flash` (backup), wire `apps/brain/brain/read/vision.py` to read `ops_vision_standard` instead of legacy `vision`, and run GLM-5.4's recommended 40-page real POP document validation (tech packs, cost/pre-pack sheets, AQL sheets, Chinese factory scans) before locking long-term.

## Sample and routes

- **Sample:** 12 dense rendered POP operational document images (costing grids, PO packing tables, pre-pack ratio matrices, AQL inspection sheets, customs/HTS schedules) with mild skew/tilt, scan noise, low-contrast alternating shading, and confusable SKU/PO/numeric columns — **5 exact target fields per image = 60 fields per pass × 2 passes (120 field checks per model)**.
- **Truth source:** Exact ground-truth values rendered into each fixture, scored by deterministic field-level exact match (errors and unparseable JSON counted as misses).
- **Routes:** Exact owner-locked 7-model standard-vision slate — OpenRouter (`/api/v1/chat/completions`, `reasoning.effort="low"` where supported, `max_tokens=1800`, DeepSeek pinned `provider.quantizations=["fp8"]` + `provider.sort="price"`) and Straitly direct (`https://api.straitly.ai/v1/chat/completions`) for `meta-llama/muse-spark-1.3-contributor`. Total run cost: **$0.0295**.

## Results (12 images × 5 fields = 60 fields × 2 passes)

| Model / route | Pass 1 | Pass 2 | Errors | p50 (s) | p95 (s) | USD / 1,000 | Verdict |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `meta/muse-ember-1.1` (OpenRouter, low) | **100.0% (60/60)** | **100.0% (60/60)** | 0 | 1.484 | 2.203 | 0.2726 | **Winner** |
| `mistralai/mistral-5-flash` (OpenRouter, low) | 98.3% (59/60) | 98.3% (59/60) | 0 | 1.703 | 3.031 | 0.4256 | **Backup #1** |
| `xiaomi/mimo-v2.6-flash` (OpenRouter, low) | 96.7% (58/60) | 96.7% (58/60) | 0 | 4.320 | 14.453 | 0.1066 | Backup #2 |
| `deepseek/deepseek-v4.1-flash-1214` (OpenRouter cheapest fp8) | 95.0% (57/60) | 96.7% (58/60) | 0 | 1.687 | 4.031 | 0.1421 | Below top 2 |
| `google/gemma-4-31b-it` (OpenRouter) | 93.3% (56/60) | 96.7% (58/60) | 0 | 0.914 | 3.172 | 0.0657 | Demoted (quality) |
| `z-ai/glm-5.3-flash` (OpenRouter, low) | 98.3% (59/60) | 85.0% (51/60) | 0 | 0.718 | 1.953 | 0.2153 | Rejected (unstable) |
| `meta-llama/muse-spark-1.3-contributor` (Straitly) | 0.0% (0/60) | 0.0% (0/60) | 24 | 9.250 | 12.406 | 0.0000 | HTTP 502 all 24 calls |

## Evidence archive

- Archive path: `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-hard-vision-std-12x5.zip`
- File count: `3` (harness script, summary JSON, raw per-image outputs)
- SHA-256 (first 16 hex chars): `d1e9fe956286015b`
