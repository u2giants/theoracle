---
summary: Coolify v4 /envs API returns every env var in plaintext even with log redaction enabled — filter narrowly and never print raw responses.
kind: ops
status: current
read-when: Reading or changing oracle-brain env vars through the Coolify API, or auditing the 2026-11-05 local transcript exposure
---

# Coolify `/envs` API returns plaintext values — parse narrowly

> Migrated from 1Password `vibe_coding` note `nhmg3crpf75blbqd5lmopee73m` on
> 2026-12-21 (owner ruling: 1Password is for credentials only). The short
> warning is also folded directly into the Notes field of both Coolify API
> token items in 1Password.

## Scope

Coolify v4 API on the Hetz VPS (`http://hetz:8000`), application `oracle-brain`
(uuid `uge6pfm4qapktivto4981mtg`).

## What happened (2026-11-05)

During a diagnosis session (`#437`), calling
`GET /api/v1/applications/uge6pfm4qapktivto4981mtg/envs` with the
release-session deploy token returned **every** environment variable in
plaintext inside the `real_value` / `value` fields — even though the
application has `redact_all_env_values_in_logs=true`.

The raw response contained `DATABASE_URL` (with password), `DIRECT_URL`,
`SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `OPENROUTER_API_KEY`,
`SCALEDOWN_API_KEY`, `BRAIN_SHARED_TOKEN`, `BRAIN_META_API_KEY`, Coolify manual
webhook secrets, and the server sentinel token. It landed only in that local
session transcript (MiMo session `ses_ffe5e53cd4c93ffeoxM2HwUc87` on
`ah-desktop`).

Per standing owner rules (2026-10-27 / 2026-11-02): exposed only on that
computer → redact where possible and leave the values; no rotation, no rotation
issue. Treat local transcript backups of that session as sensitive.

## Required handling

- When reading or changing an `oracle-brain` env var (for example,
  `BRAIN_IMAGE_TAG`) through the Coolify API, filter the JSON strictly to the
  **one** key you need (for example, `ConvertFrom-Json | Where-Object key -eq ...`).
- **Never** print, log, paste, or curl the raw `/envs` response into an
  unsanitized log, file, or chat.
- Inject Coolify API tokens through 1Password `op_run` with `op://` references;
  never pass tokens or database URLs in command-line arguments.
- For database access, pipe the session pooler URL from 1Password item
  `Supabase DB Direct URL - The Oracle (CURRENT PROD, theoracle)` field
  `oracle_session_pooler` on stdin.
- Token items: `Coolify API token - Oracle deploy - release sessions only
  (theoracle)` (deploy key) and `Coolify API token - Oracle read-only observer
  (theoracle, experiments)`. Coolify owns the app runtime layer;
  `u2giants/ansible` owns only the host.
