---
summary: "AGENTS.md section 12: every environment variable with purpose, where it is stored and whether dev and production need it; no values."
kind: living
status: current
read-when: adding, renaming or debugging an environment variable or credential
---

<!-- Moved verbatim from AGENTS.md (issue #22). AGENTS.md is the router. -->

## 12. Credentials and environment

| Variable | Purpose | Stored where | Required in dev | Required in prod |
|---|---|---|---|---|
| `DATABASE_URL` | app DB access via Supabase transaction pooler | `.env.local`, Vercel, Trigger.dev | yes | yes |
| `DIRECT_URL` | migrations/admin DB access via session pooler | `.env.local`, Vercel, Trigger.dev | yes | yes |
| `NEXT_PUBLIC_SUPABASE_URL` | browser Supabase URL | `.env.local`, Vercel | yes | yes |
| `NEXT_PUBLIC_SUPABASE_ANON_KEY` | browser anon key | `.env.local`, Vercel | yes | yes |
| `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` | browser publishable key | `.env.local`, Vercel | yes | yes |
| `SUPABASE_SERVICE_ROLE_KEY` | server-side privileged Supabase access | `.env.local`, Vercel, Trigger.dev | yes | yes |
| `ANTHROPIC_API_KEY` | Anthropic adapter | `.env.local`, Vercel, Trigger.dev | yes | yes |
| `OPENAI_API_KEY` | OpenAI adapter + embeddings | `.env.local`, Vercel, Trigger.dev | yes | yes |
| `OPENAI_ORG_ID` | Optional OpenAI organization passed to the OpenAI SDK | `.env.local`, Vercel, Trigger.dev | optional | optional |
| `GOOGLE_CLOUD_PROJECT` | Vertex adapter project | `.env.local`, Vercel, Trigger.dev | yes | yes |
| `GOOGLE_CLOUD_LOCATION` | Vertex region | `.env.local`, Vercel, Trigger.dev | yes | yes |
| `GOOGLE_APPLICATION_CREDENTIALS_JSON` | service-account JSON content for Vertex ADC bootstrapping | Vercel/Trigger.dev secret, optional local | no | yes |
| `GOOGLE_GEMINI_REQUEST_TIMEOUT_MS` | Optional timeout override for the direct Google Gemini adapter | `.env.local`, Vercel, Trigger.dev | optional | optional |
| `GEMINI_API_KEY` | Optional direct Gemini API key for `google/*` routes; `GoogleGeminiAdapter` falls back to `GOOGLE_APPLICATION_CREDENTIALS_JSON` OAuth when unset | `.env.local`, Vercel/Trigger.dev secret if used | no | no |
| `GOOGLE_VERTEX_CONTEXT_CACHE_GCS_BUCKET` | temp GCS bucket for oversized file-backed Vertex caches | env/secret | optional | recommended |
| `GOOGLE_VERTEX_CONTEXT_CACHE_GCS_PREFIX` | temp GCS prefix for those uploads | env/secret | optional | optional |
| `GOOGLE_VERTEX_BATCH_GCS_BUCKET` | GCS bucket for Vertex Batch Prediction JSONL I/O (D14) | env/secret | optional | required if batch mode + Vertex |
| `GOOGLE_VERTEX_BATCH_GCS_PREFIX` | Object prefix inside the batch bucket | env/secret | optional | optional |
| `DEEPSEEK_API_KEY` | DeepSeek adapter | `.env.local`, Vercel, Trigger.dev | optional | optional |
| `META_MUSE_API_KEY` | Meta Muse adapter | `.env.local`, Vercel Production (sensitive), Trigger.dev prod (set 2026-09-28, #49) | optional | optional |
| `STEPFUN_API_KEY` | StepFun adapter (account limited to 10 requests/minute) | `.env.local`, Vercel Production (sensitive), Trigger.dev prod (set 2026-09-28, #49) | optional | optional |
| `ZAI_API_KEY` | Z.ai GLM adapter (on hold by owner decision 2026-09-28; stored key lacks general-endpoint balance) | `.env.local` only; not in Vercel or Trigger.dev prod | optional | not set |
| `META_MUSE_BASE_URL` / `ZAI_BASE_URL` / `STEPFUN_BASE_URL` | Optional base-URL overrides for the three OpenAI-compatible adapters (defaults in `docs/configuration.md`) | `.env.local` only unless a region override is needed | optional | not set in prod |
| `DASHSCOPE_API_KEY` | Qwen adapter | `.env.local`, Vercel, Trigger.dev | optional | optional (set in prod 2026-06-25 for the Qwen vision model) |
| `DASHSCOPE_BASE_URL` | Qwen adapter region override (default `dashscope-us`; set to the `dashscope-intl` compat endpoint in prod) | `.env.local`, Trigger.dev | optional | recommended when using `qwen/*` models served only on intl |
| `OPENROUTER_API_KEY` | model catalog enrichment; explicitly admitted isolated original reading / holistic processing | 1Password canonical item below; existing Vercel settings | optional | optional |
| `STRAITLY_API_KEY` / `BRAIN_STRAITLY_API_KEY` | Straitly AI gateway (`https://api.straitly.ai/v1`) for non-OpenAI, non-Anthropic, non-decision models in `apps/brain`, plus any model routed to Straitly in POP Admin AI Settings > Model Endpoints (popcre/shared-db#7623; Straitly has no batch tier, so those models run synchronously) (DeepSeek, Qwen, Gemini, etc.; GLM moved to `GLM_API_KEY` in #801) | 1Password vault `vibe_coding` item `pwgjqcigt4mzv7lzmom2ocvrki` (`straitly ai api endpoint API key`), `.env.local`, Coolify (`oracle-brain`) | optional | yes when non-OpenAI/Anthropic models are seated |
| `ANTHROPIC_API_KEY` / `BRAIN_ANTHROPIC_API_KEY` | Anthropic direct API for `anthropic/*` and `claude-*` models in `apps/brain` (owner ruling 2026-12-02, #801) | 1Password `vibe_coding` item `3onekcbg3dxnazpnt36d4yzfcq` ("ai provider api keys openai deepseek claude"), field `claude anthropic Oracle API Key haiku-only` (Oracle-scoped key, rotated 2026-12-09. Claude Haiku 5.5 is the only Claude model approved for The Oracle and was verified in production. Anthropic's Haiku-only workspace has a zero request limit for every other Claude model group shown in its rate limits); Coolify (`oracle-brain`) as `ANTHROPIC_API_KEY` in both production and preview | optional (falls back to OpenRouter) | yes when Claude models are seated |
| `GLM_API_KEY` / `BRAIN_GLM_API_KEY` | GLM subscription (`api.z.ai` coding endpoint) for `z-ai/*` models; on failure the brain falls back to the cheapest OpenRouter provider (#801) | 1Password `vibe_coding` item `vvfofkw3vh3sc2of32yjfta2hm` (`credential`); Coolify (`oracle-brain`) | optional (falls back to OpenRouter) | yes when GLM models are seated |
| `SUBQ_API_KEY` / `BRAIN_SUBQ_API_KEY` | SubQ direct API (`https://api.subq.ai/v1`) for `subq/*` models (flat stage seat `subq/subq-savant-1.4`, owner choice 2026-12-07); calls share an 8-slot gate (SubQ allows 10 per org; 2 kept for AI sessions), back off on 429, and get at least a 600 s timeout; no fallback | 1Password `vibe_coding` item `subq api key for subq.ai SubQ Snap and SubQ Savant` (`credential`); Coolify (`oracle-brain`) | optional | yes when a SubQ model is seated |

### Production database: one route for scripts

The brain owns the Supabase **session pooler** (port 5432): it allows 15 clients, and the brain pool takes 13. A session script or poller on it can lock the brain out (2026-12-13 ~9:45 PM EST: `/health` reported `db:false`).

- Reads: use the Supabase MCP.
- Writes and long scans from a session: use **transaction mode** (port 6543). Take the 1Password field `oracle_session_pooler` (item `qcuyabwseaptvuzvtjejffi2ou`, vault `vibe_coding`), replace `:5432/` with `:6543/`, and connect with `psycopg.connect(url, prepare_threshold=None)`. Do not use session-level state (`SET` without `LOCAL`, advisory session locks, cursors across commits).
- Never use `SET default_transaction_read_only`, `SET SESSION CHARACTERISTICS` or that setting as a connection option on port 6543. Connections are shared, so the setting outlives the script: on 2026-12-24 it made Oracle's own writes fail. For a read-only script set `conn.read_only = True` (psycopg), or run `SET TRANSACTION READ ONLY` or `SET LOCAL` inside one transaction.
- Never hold a connection while you wait; reconnect per check.

| `ORACLE_MCP_TOKEN` | Static bearer token for the remote MCP knowledge endpoint (`/api/mcp/mcp`). External AI agents present it to query approved business knowledge. If unset, the endpoint rejects all requests. | `.env.local`, Vercel | optional | yes for MCP access |
| `ORACLE_MCP_ENABLED_TOOLS` | Optional CSV allowlist for remote MCP capabilities | Vercel/local env if used | optional | optional |
| `ORACLE_MCP_DISABLED_TOOLS` | Optional CSV denylist for remote MCP capabilities; overrides enabled list | Vercel/local env if used | optional | optional |
| `TRIGGER_SECRET_KEY` | Trigger.dev auth | `.env.local`, Vercel, Trigger.dev | yes | yes |
| `PROD_DIRECT_URL` | Used by the CI drift-check step to reach production Postgres | GitHub Actions repo secret (`gh secret list`) | no | yes (CI) |
| `TRIGGER_ACCESS_TOKEN` | Trigger.dev CLI auth for worker deploys (`npx trigger.dev@4.5.15 deploy`) and management-API reads | operator shell only, from 1Password item `ylzcsfbhmjyzjy65mnu6uxw67e` (see `docs/1password.md` §2a) | no | deploy-time only (never stored in an env file) |
| `TRIGGER_PROJECT_REF` | Trigger.dev project selector | `.env.local`, Vercel | optional | optional |
| `ORACLE_RUN_VECTOR_INDEXES` | Opt-in switch for expensive `99_vector_indexes.sql` migration step | shell/env when intentionally running vector index creation | optional | optional |
| `NEXT_PUBLIC_GIT_SHA` | Build metadata injected by `apps/web/next.config.ts` for admin display | generated at build time | no | no |
| `NEXT_PUBLIC_GIT_TIMESTAMP` | Build timestamp injected by `apps/web/next.config.ts` for admin display | generated at build time | no | no |
| `NODE_ENV`, `VERCEL`, `VERCEL_ENV` | Runtime/build environment metadata used by frameworks/tooling and Turbo cache keys | platform/tooling | no | yes |
| `AZURE_TENANT_ID` | Entra ID tenant GUID for the Graph backend tenant directory pull | `.env.local`, Vercel | optional | optional |
| `AZURE_GRAPH_CLIENT_ID` | Entra app (Application) ID — same `TheOracle` app as SSO | `.env.local`, Vercel | optional | optional |
| `AZURE_GRAPH_CLIENT_SECRET` | Client secret for app-only Graph client_credentials calls. Distinct from the SSO secret (which lives in Supabase). | `.env.local`, Vercel | optional | optional |
| `TEAMS_NOTIFICATION_PRIVATE_KEY` | PEM key the webhook uses to decrypt Graph transcript notifications | Vercel (webhook) | optional | yes for Teams ingestion |
| `TEAMS_WEBHOOK_CLIENT_STATE` | Shared secret on every notification (webhook verifies, worker sets) | Vercel + Trigger.dev | optional | yes for Teams ingestion |
| `TEAMS_NOTIFICATION_URL` | Public webhook URL the worker registers as the subscription target | Trigger.dev | optional | yes for Teams ingestion |
| `ORACLE2_SEAL_PUBLIC_KEY` | Hex-encoded 32-byte Ed25519 public key for seal verification (oracle_brain.seal). **UNKNOWN until host wiring** — not yet set in any environment. | TBD (host) | optional | TBD |
| `ORACLE2_SEAL_SIGNER_KEY_FILE` | Path string to a file holding the hex-encoded 32-byte Ed25519 private key for the isolated signer child. The parent process holds only this path and never reads the file into Python objects. The signer child is spawned with a scrubbed environment that carries the path; key material is loaded only inside the child (`python -m oracle_brain.seal_signer`). There is no `ORACLE2_SEAL_PRIVATE_KEY*` variable in the parent environment. **UNKNOWN until host wiring.** | TBD (host) | optional | TBD |
| `TEAMS_NOTIFICATION_PUBLIC_CERT` | Base64 DER public cert Graph encrypts notifications with | Trigger.dev | optional | yes for Teams ingestion |
| `TEAMS_NOTIFICATION_CERT_ID` | Identifier for the cert above (`oracle-teams-adhoc-1`) | Trigger.dev | optional | yes for Teams ingestion |
| `RECALL_API_KEY` | Recall.ai API key — creates Teams meeting bots and sends bot chat messages | Vercel + Trigger.dev | optional | yes for live Teams participation |
| `RECALL_WEBHOOK_SECRET` | `whsec_…` signature secret — verifies real-time `transcript.data` webhooks from Recall | Vercel | optional | yes for live Teams participation |
| `RECALL_BASE_URL` | Recall.ai region endpoint. POP Creations workspace is `https://us-east-1.recall.ai` | Vercel + Trigger.dev | optional | yes for live Teams participation |
| `RECALL_REALTIME_WEBHOOK_URL` | Public URL Recall calls for `transcript.data` events (set per-bot at create time) | Vercel | optional | yes for live Teams participation |
| `MICROSOFT_BOT_APP_ID` | Azure Bot Framework app ID — enables `@The Oracle join` command from inside Teams | Vercel | optional | required for Teams-native bot |
| `MICROSOFT_BOT_APP_PASSWORD` | Bot Framework client secret | Vercel | optional | required for Teams-native bot |
| `MICROSOFT_BOT_TENANT_ID` | Tenant ID for single-tenant Bot Framework auth; required in production, omit elsewhere for multi-tenant | Vercel | optional | required |
| `DFLOW_DIRECTORY_SYNC_ENABLED` | Feature flag for the brain DesignFlow people/roles directory sync job (default off) | `.env.local`, Coolify (brain) | optional | optional |
| `DFLOW_DIRECTORY_DATABASE_URL` | Read-only connection to the shared company Supabase holding `api.oracle_user_directory` (a different database from Oracle's own); unset makes the sync a no-op | `.env.local`, Coolify (brain) | optional | optional |
| `BRAIN_COLAB_WORKER_TOKEN` | Dedicated bearer token for Colab worker `/colab/*` pull-lease endpoints (never reuse `BRAIN_SHARED_TOKEN`; `503` on `/colab/*` when disabled or unset) | `1Password vibe_coding`, `.env.local`, Coolify (brain) | optional | optional |
| `ORACLE_MCP_TOKEN` | Dedicated bearer token for the read-only Company Map MCP endpoint (brain `/mcp`, web `/api/mcp/mcp`); never reuse `BRAIN_SHARED_TOKEN`; `503` when unset. Ceilings `ORACLE_MCP_MAX_CALLS_PER_DAY` (500) and `ORACLE_MCP_MAX_USD_PER_DAY` (5.00) | `1Password vibe_coding`, `.env.local`, Coolify (brain) | optional | optional |
| `BRAIN_COLAB_LEASE_ENABLED` | Master kill-switch for Colab `/colab/*` pull-lease endpoints (default `false`; `503` when disabled) | `1Password vibe_coding`, `.env.local`, Coolify (brain) | optional | optional |
| `BRAIN_COLAB_LEASE_TTL_SECONDS` | Colab pull-lease TTL in seconds (default `900`, validated `60..1800`) | `1Password vibe_coding`, `.env.local`, Coolify (brain) | optional | optional |
| `BRAIN_COLAB_MAX_BATCH_SIZE` | Maximum prompts leased per Colab `/colab/lease` batch (default `64`, validated `1..256`) | `1Password vibe_coding`, `.env.local`, Coolify (brain) | optional | optional |
| `BRAIN_MESSAGE_RELATIONS_MODEL` | Dedicated relations model fallback for message-intake sources (`origin IS NOT NULL`; overridden by `cmap.model_seat` stage `relations_messages`) | `.env.local`, Coolify (brain) | optional | optional |
| `BRAIN_SECOND_RELATIONS_MODEL` | Second model for uploaded-document relations (overridden by the `relations_second` seat); unset keeps one call per passage | `.env.local`, Coolify (brain) | optional | optional |
| `BRAIN_OPENAI_API_KEY` | Direct OpenAI key override for native `/v1/batches` (`llm_batch.py`) and `openai/*` calls in `llm.py` unless POP Admin Model Endpoints routes the model elsewhere (`PR #772`; falls back to `OPENAI_API_KEY`; translates `reasoning` -> `reasoning_effort` and `max_tokens` -> `max_completion_tokens`) | `1Password vibe_coding`, `.env.local`, Coolify (brain) | optional | optional |
| `BRAIN_RELATIONS_BATCH_ENABLED` | Enables the 3-round OpenAI native `/v1/batches` path on `relations_messages` (default `true`) | `.env.local`, Coolify (brain) | optional | optional |
| `BRAIN_DECISION_MODEL` | Configured OpenRouter Decisions model ID (`liquid/d1.3-ultra`, `/api/alpha/decisions`) used across `extract/flat.py`, `function_assign.py`, `intake/gate.py`, `interview/inbound.py`, `interview/profile.py`, and `read/dates.py` pre-screening (`PR #774`; ScaleDown retired) | `.env.local`, Coolify (`oracle-brain`) | optional | yes |
| `BRAIN_DECISION_FUNCTION_THRESHOLD` | Minimum OpenRouter Decisions `choice` probability kept as a `function_assign` weight (default `0.1`, top 3) | `.env.local`, Coolify (`oracle-brain`) | optional | optional |
| `BRAIN_MESSAGE_FUNCTION_MODEL` | Optional explicit model override for message-source `function_assign` (defaults to `relations_messages`, never a frontier model) | `.env.local`, Coolify (brain) | optional | optional |

Each Brain process allows six concurrent Z.ai subscription requests, shared by
its HTTP handlers and background threads. The cap comes from capacity the owner
previously observed ([PR #937](https://github.com/u2giants/theoracle/pull/937)).
Z.ai can apply a different limit at runtime.

The extraction stage requests low reasoning effort. The direct Z.ai route
sends `"reasoning_effort": "low"`. GLM-5.3-Flash, GLM-5.3 and GLM-5.4 accept
`low`, `high` and `max`. GLM-5.2 also accepts `medium`, `none`, `minimal` and
`xhigh`, and maps both `low` and `medium` to `high`. The adapter warns and omits
effort for unrecognized models or unsupported levels. OpenRouter keeps the
original reasoning options, including its output-only `exclude` flag.
See [Z.ai's chat completion reference](https://docs.z.ai/api-reference/llm/chat-completion).

When all six slots are busy, a request waits up to 45 seconds or its own timeout,
whichever is shorter. If no slot opens in time, it falls back to OpenRouter.
On a Z.ai HTTP 429 with error `1302`, the request can hold its slot through one
retry after a two-second delay or a shorter `Retry-After`. A longer `Retry-After`
sends the request to OpenRouter.

Brain uses OpenRouter for `openai/*` chat only when both direct OpenAI keys are
unset. A direct API error stays on the direct route. The `openai-api/*` chat
route always requires a direct key. Brain's OpenAI embeddings use OpenRouter.

**Canonical OpenRouter credential:** vault `vibe_coding`, existing note
`OpenRouter API Key - The Oracle (local .env.local)`, item
`62ieeyycs4ierflalbbbt5pq5i`, concealed field `OPENROUTER_API_KEY`.
Use `op://vibe_coding/62ieeyycs4ierflalbbbt5pq5i/OPENROUTER_API_KEY` for protected
injection. Search tags include `openrouter`, `oracle`, `the-oracle`, `production`,
`runtime-secrets` and `api-key`. The title is retained for existing references;
the note identifies current Vercel scope, endpoint, uses and owner. On 2026-10-11
two stray quotation marks were removed from the stored value; the same credential
was authenticated and verified against Oracle's existing Vercel setting. Do not
strip, reconstruct or print it. OpenRouter's credit is separate from direct OpenAI's
account; the direct account's exhausted-credit hold does not describe OpenRouter.
Company processing still requires a current exact provider/account/endpoint/terms
registration. Isolated clients select OpenRouter explicitly with OpenAI-only routing,
no provider fallback and non-training routes; existing direct OpenAI capability stays.

The Teams transcript app also needs the Graph **Application** permissions `OnlineMeetingTranscript.Read.All` + `CallTranscripts.Read.All` (tenant admin consent) and a Teams application access policy. For exact sources and setup notes, read `docs/configuration.md`.

The next three notes moved here from §11 on 2026-12-24. Where they suggest the session pooler for a script, the newer rule in "Production database: one route for scripts" above wins.

### Supabase project cutovers have platform integration surfaces

What changed:
The production Supabase project moved from Ohio (`PRIVATE_REFERENCE_SHA256_653f9df957f0c83b86b981047af863c26ed0d6834d758d4d335113fdba99c74b`, now `oracle.old`) to N. Virginia (`PRIVATE_REFERENCE_SHA256_9190ea2866aa7bf92e2806946d58e5728957851544cade4e900fa8436872652d`, `theoracle`) on 2026-06-20.

Why:
A Supabase project cutover is not just `DATABASE_URL` / `DIRECT_URL` / browser key rotation. Vercel, GitHub, Trigger.dev, Supabase Auth providers, Microsoft Entra redirect URIs/client secrets, Supabase.com project integrations, and Recall live-bot envs can all hold project-specific URLs or secrets.

Future sessions should:
Use `docs/deployment.md` "Supabase project cutover checklist" before declaring a cutover done. Vercel's Supabase integration may inject `SUPABASE_*` / `POSTGRES_*` env vars that this app does not read; the runtime still depends on `NEXT_PUBLIC_SUPABASE_*`, `SUPABASE_SERVICE_ROLE_KEY`, `DATABASE_URL`, and `DIRECT_URL`.

### The prod DIRECT host is IPv6-only — query prod via the session pooler from a local script

Looks like:
The 1Password "Supabase DB Direct URL - The Oracle (CURRENT PROD …)" `password` field (`postgres@db.PRIVATE_REFERENCE_SHA256_9190ea2866aa7bf92e2806946d58e5728957851544cade4e900fa8436872652d.supabase.co:5432`) is the obvious connection string to run a local Node/psql script against prod.

Actually:
That direct host now resolves to an **IPv6-only** address. A v4-only machine fails with `getaddrinfo ENOENT` (it resolved once mid-session, then stopped — don't trust intermittent success). Use the **session pooler** instead — same 1Password item, field **`oracle_session_pooler`**: `postgresql://postgres.PRIVATE_REFERENCE_SHA256_9190ea2866aa7bf92e2806946d58e5728957851544cade4e900fa8436872652d:<db-pw>@aws-1-us-east-1.pooler.supabase.com:5432/postgres`.

Why:
Username MUST be `postgres.<ref>` (plain `postgres` → `tenant/user not found`); the pool host prefix is `aws-1` not `aws-0` (Ohio was `aws-1-us-east-2`); the host is region-wide and the username's ref does the tenant routing. Don't guess the pool host — copy it from the Supabase dashboard **Connect → Session pooler**, or read the `oracle_session_pooler` field.

### Local `.env.local` still points at `oracle.old`

What changed / verified:
As of 2026-06-26, local `C:\repos\oracle\.env.local` still points `DIRECT_URL`,
`DATABASE_URL`, and browser Supabase URL at the previous Ohio Supabase project
`PRIVATE_REFERENCE_SHA256_653f9df957f0c83b86b981047af863c26ed0d6834d758d4d335113fdba99c74b` (`oracle.old`), not current prod
`PRIVATE_REFERENCE_SHA256_9190ea2866aa7bf92e2806946d58e5728957851544cade4e900fa8436872652d`.

Future sessions should:
Never run production migrations from the local env by default. Override
`DIRECT_URL`/`DATABASE_URL` with the current-prod 1Password item
`Supabase DB Direct URL - The Oracle (CURRENT PROD, theoracle,
PRIVATE_REFERENCE_SHA256_9190ea2866aa7bf92e2806946d58e5728957851544cade4e900fa8436872652d)` field `oracle_session_pooler`, then run
`corepack pnpm --filter @oracle/db migrate`.
