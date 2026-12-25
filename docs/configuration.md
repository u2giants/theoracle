---
summary: Every environment variable and runtime setting, where it comes from and what fails when it is missing, including answer budgets and model settings.
kind: living
status: current
read-when: adding or changing configuration, env vars, secrets or feature flags
---

<!-- Privacy rendering: infrastructure references are non-executable publication placeholders. Original Git blob 44b7702303709c660fbd02ef33d9601f2f03b453 at ab73ef791ad48f187fa5d2998428aec99ce6bd82; exact originals are retained in the #27 private custody archive. No obligations, authority, timing or acceptance are changed. -->
# Configuration

Every environment variable, where it comes from, and what fails when it's missing.

## Connected employee-answer budgets

`ORACLE_CHAT_EVIDENCE_MAX_CHARACTERS` defaults to 18000 (integer 2000–60000).
`ORACLE_CHAT_ADDITIONAL_DOMAIN_SEARCHES` defaults to 2 (integer 0–6). Both are optional
server runtime environment variables; invalid configured values fail loudly. The latter
bounds extra domain-specific passes for multi-domain questions. Setting it to zero retains
the initial search and reviewed relationship support expansion. Truncation and omitted
domain expansion are observable, not represented as complete knowledge. No secret values.

## Environment variables — required

Oracle 2 and the old workers were removed in #398 (2026-11-04); variables used only by the deleted code were removed from this list.

`NEXT_PUBLIC_POP_ADMIN_URL` optionally overrides `https://admin.designflow.app` for the embedded admin pages. A base path is supported. Query strings and fragments are ignored with a warning. Automatic sign-in requires HTTPS or a localhost loopback URL.

| Variable | Purpose | Source | Required (dev) | Required (prod) | Notes |
|---|---|---|---|---|---|
| `DATABASE_URL` | Supabase Postgres — **Transaction pooler** (port 6543, IPv4) — used by Drizzle for application queries from Vercel Functions | Supabase → Project Settings → Database → Connection string → **Transaction pooler** (toggle "Use IPv4 connection (Shared Pooler)" ON) | yes | yes | When using Drizzle through a transaction pooler, prepared statements must be off. The client in `packages/db/src/client.ts` handles this. |
| `DIRECT_URL` | Supabase Postgres — **Session pooler** (port 5432, IPv4) — used by `drizzle-kit` and the migration runner | Supabase → Project Settings → Database → Connection string → **Session pooler** | yes | yes | Migrations need a non-transaction-pooler connection. Do NOT use "Direct connection" — it's IPv6-only on new Supabase projects. |
| `NEXT_PUBLIC_SUPABASE_URL` | Supabase project URL, exposed to the browser | Supabase → Project Settings → API → Project URL | yes | yes | Public by design. |
| `NEXT_PUBLIC_SUPABASE_ANON_KEY` | Supabase anon key for browser client | Supabase → Project Settings → API → `anon` `public` | yes | yes | Public by design. RLS protects everything; never bypass it from the browser. |
| `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` | Newer alias of the anon key | Supabase → Project Settings → API | yes | yes | Same value as anon key. |
| `SUPABASE_SERVICE_ROLE_KEY` | Bypasses RLS. Server-side only — never in any file that ships to the browser. | Supabase → Project Settings → API → `service_role` `secret` | yes | yes | Treat like a database password. |
| `ANTHROPIC_API_KEY` | Direct Anthropic API key — `AnthropicAdapter` uses it for interview chat (Claude Haiku 4.5) | https://console.anthropic.com/settings/keys | yes | yes | The SDK reads this env var automatically. Loaded by the worker / chat route's adapter constructor via `process.env.ANTHROPIC_API_KEY`. |
| `GOOGLE_CLOUD_PROJECT` | GCP project ID for Vertex AI — `VertexGeminiAdapter` uses it for extraction (Gemini 2.5 Flash) and synthesis | The active Oracle GCP project. Currently: `vertex-ai-497120`. | yes | yes | Set the value in `.env.local`, AND ensure ADC is configured (`gcloud auth application-default login`) so the SDK can authenticate. |
| `GOOGLE_CLOUD_LOCATION` | Vertex region | Pick a region with Gemini Flash availability. Currently: `us-central1`. | yes | yes | The `VertexGeminiAdapter` defaults to `us-central1` if unset; setting it explicitly is preferred. |
| `GEMINI_API_KEY` | Optional direct Gemini Developer API key for `GoogleGeminiAdapter`. If unset, the adapter uses `GOOGLE_APPLICATION_CREDENTIALS_JSON` to mint an OAuth token for the Gemini API. | Google AI Studio / Gemini API keys | optional | optional | `google/*` routes need either this key or `GOOGLE_APPLICATION_CREDENTIALS_JSON`. This does not replace Vertex credentials for existing `vertex/*` routes. |
| `GOOGLE_GEMINI_REQUEST_TIMEOUT_MS` | Per-request timeout (ms) for `GoogleGeminiAdapter` `generateContent` calls (both the API-key SDK path and the service-account OAuth/REST path). | A positive integer in ms | optional | optional | Defaults to **180000** (3 min). Replaced a hard-coded 60s that aborted dense `google/gemini-2.5-flash` extraction on image-derived transcripts at ~60.1s (2026-06-26 bug fix). Only lower it deliberately — dense diagram extraction legitimately runs ~60s+. |
| `GOOGLE_VERTEX_CONTEXT_CACHE_GCS_BUCKET` | Temporary GCS bucket used by `VertexGeminiAdapter` when it needs to build a file-backed explicit cache from a large local artifact | A bucket in the same GCP project/region as Vertex when possible | optional | recommended for large-document workloads | Required only for the oversized file-backed cache path. If unset, the adapter falls back to text-prefix caching only. |
| `GOOGLE_VERTEX_CONTEXT_CACHE_GCS_PREFIX` | Object prefix inside the temporary cache bucket | Any short prefix, e.g. `oracle-context-cache` | optional | optional | Defaults to `oracle-context-cache`. Keeps temporary uploaded cache-source objects grouped for cleanup. |
| `GOOGLE_VERTEX_BATCH_GCS_BUCKET` | GCS bucket used by `VertexGeminiAdapter.submitBatch` for JSONL input/output of Vertex Batch Prediction jobs (D14, ~50% off) | A regional bucket in the same region as your Vertex deployment, with the SA granted `roles/storage.objectAdmin` | optional | required to use batch mode | Required only when `extraction_dispatch_mode = 'batch'` and the chosen route's provider is `vertex`. Throws a clear error at `submitBatch` if missing. |
| `GOOGLE_VERTEX_BATCH_GCS_PREFIX` | Object prefix inside the batch GCS bucket | Any short prefix, e.g. `oracle-batch` | optional | optional | If set, batch I/O lives under `gs://$BUCKET/$PREFIX/oracle-batch-<uuid>/`. If unset, lives under `gs://$BUCKET/oracle-batch-<uuid>/`. |
| `OPENAI_API_KEY` | Direct OpenAI API key — `OpenAIAdapter` uses it for fallback / schema-repair routes (GPT-4o-mini) AND `text-embedding-3-small` (1536-dim embeddings) | https://platform.openai.com/api-keys | yes | yes | Embeddings are required for hybrid retrieval and contradiction ANN search. Without this key, embeddings fall back to a deterministic zero vector and similarity becomes meaningless. |
| `OPENAI_ORG_ID` | Optional OpenAI organization passed to the OpenAI SDK. | OpenAI organization settings | optional | optional | Only needed for accounts that require selecting an org. The adapter omits it when unset. |
| `DEEPSEEK_API_KEY` | Direct DeepSeek API key — `DeepSeekAdapter` uses `api.deepseek.com` (OpenAI-compatible). DeepSeek inference is ALWAYS direct, never OpenRouter. | https://platform.deepseek.com/api_keys | recommended | **required** (transcript summary targets `deepseek/deepseek-v4-flash`) | Without it, the DeepSeek adapter is omitted from `buildStandardAdapters()` (loud `console.error`, NOT silent) and any worker / chat request routed to a `deepseek/*` model fails with "no adapter registered for provider deepseek" and falls back to the next pool candidate. |
| `DASHSCOPE_API_KEY` | Alibaba DashScope key — `QwenAdapter` uses `dashscope-us.aliyuncs.com/compatible-mode/v1` (OpenAI-compatible). | https://bailian.console.alibabacloud.com → API Key (International region) | optional | recommended | Same omitted-when-missing behavior as DeepSeek above. Only required if any `qwen/*` model is selected in a stage's pool. **Region matters — set `DASHSCOPE_BASE_URL` accordingly.** `dashscope-intl.aliyuncs.com/compatible-mode/v1` IS the OpenAI-compatible endpoint for the INTL region (CONFIRMED 2026-06-25: it serves `qwen3-vl-235b-a22b-thinking` and the org key authenticates there; `dashscope-us` returned 401 for that same key). Set `DASHSCOPE_BASE_URL` to point the adapter at the region that serves your selected model — prod uses the intl endpoint. |
| `DASHSCOPE_BASE_URL` | Overrides the QwenAdapter base URL (default `https://dashscope-us.aliyuncs.com/compatible-mode/v1`). | n/a — set to `https://dashscope-intl.aliyuncs.com/compatible-mode/v1` for the intl region. | optional | recommended (intl) | Read at runtime by `qwen-adapter.ts` via `process.env.DASHSCOPE_BASE_URL`. Must match the region your `DASHSCOPE_API_KEY` + selected `qwen/*` model live in. Applies to ALL Qwen calls (vision, extraction, translation). |
| `META_MUSE_API_KEY` | Meta Muse key — `MetaMuseAdapter` uses `https://api.meta.ai/v1` (OpenAI-compatible; override with `META_MUSE_BASE_URL`). Models: `muse-spark-1.3`, `muse-spark-1.2`, `muse-spark-1.1`. `muse-spark-1.3-contributor` is retired (owner, 2026-12-22): Oracle's key gets 404 `model_not_found` for it. | 1Password `vibe_coding` → "Meta ai Muse Spark API Key" | optional | optional | Omitted-when-missing like DeepSeek. Only needed if a `meta_muse/*` model is selected in a pool. Muse Spark reasons internally, so keep output caps generous (a 200-token cap can return empty content). Live-smoked 2026-09-28. Set in Vercel Production on 2026-09-28 (#49). |
| `ZAI_API_KEY` | Z.ai GLM key — `ZaiGlmAdapter` uses `https://api.z.ai/api/paas/v4` by default (override with `ZAI_BASE_URL`). Models: `glm-5.3`, `glm-5.3-flash`, `glm-5.3-flashx`, `glm-5.2`, `glm-5.1`, `glm-5`, `glm-4.7` and older. | 1Password `vibe_coding` → "GLM z.ai API" (field "api key") | optional | optional | Omitted-when-missing. As of 2026-09-28 the stored key has no pay-as-you-go balance on the general endpoint (429 "Insufficient balance"); it only works on the Coding Plan endpoint `https://api.z.ai/api/coding/paas/v4`. Top up the general account before selecting `zai/*` in production. |
| `STEPFUN_API_KEY` | StepFun key — `StepFunAdapter` uses `https://api.stepfun.ai/v1` (override with `STEPFUN_BASE_URL`). Catalog eval route: `step-5-preview`. | https://platform.stepfun.ai | optional | optional | Omitted-when-missing. Key: 1Password "stepfun step5 ai api key" (field `credential`); live-smoked 2026-09-28 (generateText, generateObject on `step-5-preview`). Set in Vercel Production on 2026-09-28 (#49). |
| `ORACLE_RUN_VECTOR_INDEXES` | Opt-in flag for expensive vector index migration file `packages/db/migrations/sql/99_vector_indexes.sql`. | Shell/env only when intentionally creating HNSW indexes | optional | optional | Set to `1` when you want the migration runner to execute the opt-in vector-index file. Omit for normal migration runs. |
| `NEXT_PUBLIC_GIT_SHA` | Build commit SHA displayed in admin surfaces. | Generated by `apps/web/next.config.ts` at build time | no | no | Do not set manually; `next.config.ts` injects it from `git rev-parse HEAD`. |
| `NEXT_PUBLIC_GIT_TIMESTAMP` | Build commit timestamp displayed in admin surfaces. | Generated by `apps/web/next.config.ts` at build time | no | no | Do not set manually; `next.config.ts` injects it from `git show -s --format=%ct HEAD`. |
| `NODE_ENV`, `VERCEL`, `VERCEL_ENV` | Runtime/build environment metadata used by framework/platform tooling and Turbo cache keys. | Node/Vercel/Turbo | no | yes | Listed in `turbo.json` so cache keys account for platform/runtime mode. |
| `AZURE_TENANT_ID` | Entra ID tenant GUID. Used by the admin "M365 users not yet in Oracle" card to mint app-only Graph tokens. | Entra ID → Overview → Tenant ID | optional | optional | Production value: `1caeb1c0-a087-4cb9-b046-a5e22404f971`. All three `AZURE_*` vars must be set together; missing any one renders the M365 card as "not configured." |
| `AZURE_GRAPH_CLIENT_ID` | Entra app registration (Application/Client) ID. Same `TheOracle` app that owns the user-facing SSO; the Graph backend uses it with a separate client secret. | Entra ID → App registrations → TheOracle → Overview | optional | optional | Production value: `ed0b64b2-2cb1-44b1-817e-ef1cb1da5bcc`. App needs the Graph `User.Read.All` **Application** permission (directory pull) and, for Teams transcript ingestion, `OnlineMeetingTranscript.Read.All` + `CallTranscripts.Read.All` (tenant-wide) — all with tenant admin consent. Transcripts also need a Teams application access policy (see deployment.md). |
| `AZURE_GRAPH_CLIENT_SECRET` | Client secret for the backend Graph client. Distinct from the SSO secret stored in Supabase. | Entra app → Certificates & secrets → New client secret (name `oracle-graph-backend`) | optional | optional | Rotate independently of the SSO secret. Long-lived (2y) — calendar the expiry. |
| `RECALL_API_KEY` | Recall.ai API key for creating Teams meeting bots and sending bot chat messages. | Recall.ai dashboard | optional | required for live Teams participation | Set in **Vercel** for `/api/teams/live/start`. |
| `RECALL_BASE_URL` | Recall.ai region base URL. | Recall.ai region/workspace | optional | required for live Teams participation | Defaults to `https://us-east-1.recall.ai` when unset (POP Creations workspace is US East, N. Virginia). Using the wrong region causes 403/404 on every bot create or chat-message call. |
| `RECALL_WEBHOOK_SECRET` | Recall workspace verification secret (`whsec_...`) used to verify real-time transcript webhooks. | Recall.ai dashboard → API keys/secrets | optional | required for live Teams participation | Set in **Vercel**. The webhook rejects unsigned or invalid requests, and signed ones whose time is more than five minutes from now (#2085). |
| `RECALL_REALTIME_WEBHOOK_URL` | Public URL Recall should call for `transcript.data` events. | `https://oracle.designflow.app/api/teams/live/recall` | optional | required for live Teams participation | Used by `/api/teams/live/start` when creating a bot. |
| `MICROSOFT_BOT_APP_ID` | Azure Bot / Teams app bot App ID. | Azure Bot registration | optional | required to add Oracle from Teams | Set in **Vercel**. The Azure Bot messaging endpoint is `/api/teams/bot/messages`. |
| `MICROSOFT_BOT_APP_PASSWORD` | Bot client secret/password used by Bot Framework auth. | Azure Bot registration / app registration secret | optional | required to add Oracle from Teams | Set in **Vercel** only. Never expose to the browser. |
| `MICROSOFT_BOT_TENANT_ID` | Tenant ID for single-tenant Bot Framework auth. | Entra tenant ID | optional | required | Production refuses to start the bot without it (#2083). Elsewhere, if unset, the bot auth is configured as multi-tenant. |

`.env.local` lives at the **monorepo root**. Next.js, the migration runner, the smoke runners, and the wet-test runner all load it explicitly via `dotenv` from there. Next.js's default behavior of reading `.env.local` only from the app directory is overridden in `apps/web/next.config.ts`.


## Google Cloud / Vertex AI authentication

The `VertexGeminiAdapter` authenticates via **Application Default Credentials** (ADC). The SDK looks for credentials in this order:

1. `GOOGLE_APPLICATION_CREDENTIALS` env var pointing at a service-account JSON (production-style).
2. ADC from `gcloud auth application-default login` (developer-style; what we use locally).
3. Metadata server (cloud-native; Vercel / GCE / GKE).

For local development:

```powershell
gcloud config configurations create oracle      # one-time
gcloud config set project vertex-ai-497120
gcloud config set account u2giants@gmail.com
gcloud auth application-default login           # opens browser
gcloud auth application-default set-quota-project vertex-ai-497120
gcloud services enable aiplatform.googleapis.com --project=vertex-ai-497120
```

**For Vercel runtime (set 2026-05-27):** the `VertexGeminiAdapter` looks for `GOOGLE_APPLICATION_CREDENTIALS_JSON` (raw JSON content of a service-account key) FIRST, and if present writes it to a deterministic temp file then points `GOOGLE_APPLICATION_CREDENTIALS` at it before delegating to the standard ADC flow. The production Vercel env has all three set:

- `GOOGLE_APPLICATION_CREDENTIALS_JSON` — the JSON content of an SA key for `oracle-trigger-worker@vertex-ai-497120`
- `GOOGLE_CLOUD_PROJECT` = `vertex-ai-497120`
- `GOOGLE_CLOUD_LOCATION` = `us-central1`

If you enable the oversized file-backed explicit-cache path, also set:

- `GOOGLE_VERTEX_CONTEXT_CACHE_GCS_BUCKET` — writable by the same ADC/service account
- `GOOGLE_VERTEX_CONTEXT_CACHE_GCS_PREFIX` — optional grouping prefix for temporary uploaded objects

To rotate the SA key:

```powershell
$gcloud = "$env:LOCALAPPDATA\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd"
& $gcloud iam service-accounts keys create $env:TEMP\new-key.json `
  --iam-account=oracle-trigger-worker@vertex-ai-497120.iam.gserviceaccount.com `
  --project=vertex-ai-497120
# upload the file content as GOOGLE_APPLICATION_CREDENTIALS_JSON in Vercel
# then revoke the old key:
& $gcloud iam service-accounts keys delete <OLD_KEY_ID> `
  --iam-account=oracle-trigger-worker@vertex-ai-497120.iam.gserviceaccount.com
Remove-Item $env:TEMP\new-key.json -Force
```

## How env vars are managed

- **Source of truth: Vercel project Environment Variables tab.** Set them for Production and Preview. They're injected at build/runtime for the deployed app.
- **Local dev: `.env.local` at the repo root.** Gitignored. Populated by:
  - `npx vercel@latest env pull .env.local --environment=development --yes`, OR
  - Manual paste for the direct-provider keys (Anthropic / OpenAI) and Google Cloud variables, which are not stored in Vercel.
- **Vercel quirk:** "Sensitive" env vars in Vercel cannot be added to the Development environment. Either convert them to "Encrypted" or paste manually into `.env.local`.
- **Brain service env vars** live in the Coolify `oracle-brain` service environment, separate from Vercel.

## Supabase Postgres — pooler vs direct

Supabase exposes three connection modes:

| Mode | Host | Port | Use for | Notes |
|---|---|---|---|---|
| Direct connection | `db.<ref>.supabase.co` | 5432 | Nothing in this project | **IPv6-only on new projects.** Avoid. |
| Transaction pooler (shared, IPv4) | Copy exact host from Supabase, e.g. `aws-1-us-east-1.pooler.supabase.com` | 6543 | Application queries (`DATABASE_URL`) | Best for short-lived Vercel Function invocations. Prepared statements off. Do not assume the host prefix is always `aws-0`. |
| Session pooler (shared, IPv4) | Copy exact host from Supabase, e.g. `aws-1-us-east-1.pooler.supabase.com` | 5432 | Migrations + admin SQL (`DIRECT_URL`) | Holds the session for the duration of the connection — required for Drizzle migrations. Do not assume the host prefix is always `aws-0`. |

When copying URLs from Supabase, **toggle "Use IPv4 connection (Shared Pooler)" ON** on the connection page and use the host Supabase shows for that project. The current production project is in N. Virginia and uses `aws-1-us-east-1.pooler.supabase.com`.

## Supabase Auth providers

Configured in **Supabase Dashboard → Authentication → Providers**:

- **Google** — enabled. Client ID + secret from Google Cloud Console → APIs & Services → Credentials → OAuth Client ID (Web application).
- **Azure / Microsoft 365** — enabled. App registration in Entra ID for the popcre tenant only. Required Microsoft Graph delegated permissions: `openid`, `profile`, `email`, `User.Read`. Admin consent must be granted. Provider URL must be `https://login.microsoftonline.com/1caeb1c0-a087-4cb9-b046-a5e22404f971` with **no** trailing `/v2.0`; Supabase appends `/oauth2/v2.0/authorize` itself.
- **Authentik** — not used, and not planned. Albert ruled on 2026-12-24 that Microsoft 365 is the company single sign-on and Authentik is mothballed until further notice (`popcre/ai-devops` `docs/owner-rulings.md`). It was never connected to Oracle; do not wire it.
- **Email magic-link** — enabled as a fallback path. Delivery via Brevo SMTP.

The login UI (`apps/web/app/_components/login-form.tsx`) requests the `email` scope explicitly for both OAuth providers. **Do not remove that scope** — Microsoft Entra returns an empty `mail` field for accounts without an Exchange mailbox, which makes Supabase deny with "Error getting user email from external provider".

Client-secret rotation note: the Entra app `ed0b64b2-2cb1-44b1-817e-ef1cb1da5bcc` is shared by Supabase Microsoft SSO, the app-only Graph backend, and the Teams Bot Framework registration. Use `az ad app credential reset --append --display-name <purpose> ...` when creating a new secret for one consumer. Running the command without `--append` removes the other consumers' secrets and breaks sign-in/Graph/Bot auth.

## Supabase Auth SMTP — Brevo

Magic-link delivery uses Brevo as the SMTP provider:

| Setting | Value |
|---|---|
| Host | `smtp-relay.brevo.com` |
| Port | `587` (STARTTLS) |
| Username | The SMTP login shown in Brevo under Settings → SMTP & API (this account uses its account email, not an `@smtp-brevo.com` login) |
| Password | Brevo SMTP key (NOT the API key — separate field on the same page) |
| Sender email | `noreply@designflow.app` (verified in Brevo) |

Brevo's free tier (300 emails/day) is plenty for development.

**Brevo turns off an SMTP key after 90 days without a successful send,** whatever its expiry date. Staff mostly use Microsoft or Google sign-in, so this key can go quiet. The sign: email sign-in returns HTTP 500 `unexpected_failure`, and the Supabase auth log shows `535 "5.7.8 Authentication failed"` (#981). Check the key's status in Brevo. If a reactivated key is still refused, create a new one and set it as the Supabase Auth SMTP password. The current key expires December 24, 2027; it is in 1Password as **Brevo SMTP key - The Oracle sign-in email (production, Supabase Auth)**.

## Brain service settings added by the repair plan

Read by `apps/brain/brain/config.py`, passed through `apps/brain/deploy/compose.coolify.yaml`
(plan_oracle_repair_and_consultant_upgrade.md §12). The older brain variables are listed in
`plan_oracle_company_map.md` §12.

| Variable | Default | Meaning |
|---|---|---|
| `BRAIN_MIGRATE_REPLAY_ALL` | `false` | `#2104`. `true` runs every brain setup file at start-up, not only new or changed ones. When to use it: `docs/agents/13-deployment.md`, "Brain setup files". Set it back to `false` afterwards. |
| `BRAIN_COMMUNITY_PRUNE_ENABLED` | `true` | Step A1. After each successful summary build, delete stored summaries older than the newest two map versions unless a recommendation or review flag points at them. `false` keeps every old summary (answers still read only the current version). |
| `BRAIN_ANSWER_CONTEXT_TOKENS` | `12000` | Step C4. Hard token ceiling for one answer's assembled context (function report → ordered flow → relations → quotes → passages). The answer never exceeds it; ScaleDown compression is an optimisation, never a correctness dependency. |
| `BRAIN_INTAKE_ENABLED` | `false` | Message intake (`plan_pm_message_intake.md` step 1.6, `#607`). Master switch for the hourly `intake_ingest` sweep (`maybe_queue_intake`). The scheduler can use an already queued unscoped collector sweep for its hourly run. Ordinary collector completions do not reset the hourly clock. Off during Step 3.1 (use explicit CLI `--days 14` / `--thread-prefix` triggers); requires `BRAIN_INTAKE_MAX_USD`. |
| `BRAIN_INTAKE_LOG_READER_SHA256` | unset | SHA-256 verifier for the dedicated 48-character credential in 1Password, **Oracle intake cost log reader - production (read only)**. The brain's `GET /intake/cost-logs` accepts that credential only in a Bearer header and returns only timestamps and two cost fields from the last 100 hourly intake log events of the running instance. The same credential reads the cleaned seven-day log at `GET /logs` (`docs/deployment.md`, "Reading the Brain's log") and opens nothing else. Unset denies all access. For rotation, update the verifier in Coolify and deploy before retiring the previous credential. |
| `BRAIN_LOG_DIR` | unset | `#2601`. Folder for the cleaned seven-day copy of the service log. Fixed to `/data/logs` (volume `oracle-brain-logs`) in the Coolify compose; nothing to set in Coolify. Unset, as in development, keeps no copy and `GET /logs` answers `503`. |
| `BRAIN_INTAKE_MAX_USD` | unset | Message intake (plan_pm_message_intake.md step 0.1). Hard spend cap in US dollars for one intake run, across every provider the run calls (#768 task 5): sorting (the gate, priced from OpenRouter's live endpoint list) is charged first, then estimated extraction of kept threads gets what is left. Threads past the cap stay `pending`/unqueued for the next run. Live value `5.00`. Unset means intake refuses to start. |
| `BRAIN_INTAKE_COLLECT_ENABLED` | `false` | Continuous collection (`plan_context_layer_and_messy_stream_brain.md` Step 1.2, `#768`). Queues the `intake_collect` delta job and one backfill job per newly enabled roster employee. No-op unless `BRAIN_INTAKE_MAX_USD` > 0. |
| `BRAIN_PROACTIVE_JOBS_ENABLED` | `false` | Proactive jobs (`plan_context_layer_and_messy_stream_brain.md` Step 8.1, `#768`). Master switch for `daily_stream_anomalies`, `role_change_gap_trigger`, `doctor_remediate` and `offboarding_handover_check`. Each job also needs its own `cmap.proactive_job.enabled` row (admin `PUT /proactive/jobs/{key}`). Results go only to the admin feed on `/map/sources`; nothing is sent to Teams. |
| `BRAIN_USAGE_LEARNING_ENABLED` | `false` | Usage-learning tie-breakers (`plan_context_layer_and_messy_stream_brain.md` Step 8.2, `#768`). When on, the weekly `curate_learnings` job mines applied correction notes and eval misses into `cmap.usage_learning`, and answers add at most +0.15 to a matched passage's normalized score. Never crosses an authority tier or the similarity floor. Admins review and reject at `GET /learnings` / `PATCH /learnings/{id}`. |
| `BRAIN_DECISIONS_IN_ANSWERS_ENABLED` | `false` | Decision precedents in answers (`plan_context_layer_and_messy_stream_brain.md` Step 4.2, `#768`). Off: `/decisions` and `/map/decisions` work, but `/answer` gets no precedents. Turn on only after `docs/verification/context-layer-decisions-precision.md` shows a 50-record single-function sample at >= 90% correct. |
| `BRAIN_PASSAGE_SIGNATURE_SEARCH_ENABLED` | `false` | `#1920`. When on, general passages are searched by one entry per distinct text (`apps/brain/brain/passage_index.py`) instead of the vector index. It takes effect only after the one-time fill (a background thread) has finished (`cmap.passage_backfill.done_at` set); until then, and when off, search is unchanged. |
| `BRAIN_GLM_SUBSCRIPTION_ENABLED` | `true` | `#768`. Owner ruling 2026-12-08: production sets `false`, so GLM fact-pulling skips the Z.ai subscription (6 calls at a time, ~52 s each) and goes to OpenRouter's cheapest provider (`sort: price`, Relace at ~16 s median). Set `true` to go back to subscription-first routing. |
| `BRAIN_MAIN_READERS` | `3` | `#768`. Extra main-lane workers (0-16; production 16 since 2026-12-08, owner ruling: raise while the database stays idle) that only run per-source `read_source` and `classify_extract` jobs, so reading never waits behind one long whole-map job such as `function_assign`; reader 0 also runs `intake_ingest`, which the scheduled worker then leaves alone. With 3 or more readers the main worker leaves the two reading kinds to them, so `decisions` gets a turn (#1921). The main worker is the only one that schedules. The database pool default is 13 (`BRAIN_DB_POOL_SIZE`). |
| `BRAIN_INTAKE_BACKFILL_WORKERS` | `1` | `#768`. Workers (1-6) on the `intake_backfill` lane. Each loads one roster person's history, so a widened roster backfills in parallel. Each adds one database connection user. |
| `BRAIN_INTAKE_COLLECT_INTERVAL_SECONDS` | `1800` | Delta collection cadence. Capped at 1800 s in code, so configuration can never create a hold over 30 minutes. |
| `BRAIN_INTAKE_INITIAL_ROSTER` | unset | Comma-separated employee emails or ids, resolved against `public.employees` only while `cmap.intake_roster` is empty. Keep it in Coolify only; staff emails never go into SQL or the repository. |
| `CLICKUP_API_TOKEN` | unset | Message intake. ClickUp API key (1Password `clickup.com API credentials`, field **api token**). Also read by `python -m brain.intake.sizing`. |
| `BRAIN_COLAB_WORKER_TOKEN` | unset | Colab batch offload (`plan_colab_gpu_offload.md` Step 0.2). Dedicated bearer token for `/colab/*` pull-lease endpoints (never reuse `BRAIN_SHARED_TOKEN`). Source: `1Password vibe_coding` (also passed through Coolify). Optional in dev and prod; `/colab/*` returns `503` when disabled or token is unset. |
| `ORACLE_MCP_TOKEN` | unset | Read-only Company Map MCP (`plan_context_layer_and_messy_stream_brain.md` Step 7.1, `#768`). Dedicated bearer token for brain `/mcp` and web `/api/mcp/mcp`; never reuse `BRAIN_SHARED_TOKEN` (rejected with `401`). Unset: `/mcp` returns `503`. Source: 1Password `vibe_coding`, Coolify (brain). |
| `ORACLE_MCP_MAX_CALLS_PER_DAY` | `500` | Step 7.1. MCP calls allowed per UTC day (`cmap.mcp_usage`). When hit, answer-generating tools return a JSON-RPC error until the next UTC day; cheap lookups keep working. |
| `ORACLE_MCP_MAX_USD_PER_DAY` | `5.00` | Step 7.1. Estimated MCP answer spend allowed per UTC day; same behavior as the call ceiling. |
| `BRAIN_API_DOCS` | `false` | Publishes the brain's `/docs`, `/redoc` and `/openapi.json` when `true` (#2086). For a developer's machine only; leave unset in production, where the address is public. |
| `BRAIN_COLAB_LEASE_ENABLED` | `false` | Colab batch offload (`plan_colab_gpu_offload.md` Step 0.2). Master kill-switch for `/colab/*` pull-lease endpoints. Source: `1Password vibe_coding` / Coolify env. Optional in dev and prod; off by default (`/colab/*` returns `503` when disabled or token is unset). |
| `BRAIN_COLAB_LEASE_TTL_SECONDS` | `900` | Colab batch offload (`plan_colab_gpu_offload.md` Step 0.2). Lease lifetime in seconds, validated `60..1800` (enforces the <=30 minute standing rule). Source: `1Password vibe_coding` / Coolify env. Optional in dev and prod; invalid values fail startup `Settings` validation. |
| `BRAIN_COLAB_MAX_BATCH_SIZE` | `64` | Colab batch offload (`plan_colab_gpu_offload.md` Step 0.2). Maximum prompts returned per `/colab/lease` call, validated `1..256`. Source: `1Password vibe_coding` / Coolify env. Optional in dev and prod; invalid values fail startup `Settings` validation. |
| `BRAIN_MESSAGE_RELATIONS_MODEL` | unset | Message intake (`plan_pm_message_intake.md` step 2.3, `#607`). Optional env fallback for the `relations_messages` seat used on `cmap.source` rows with `origin IS NOT NULL`. When neither the `relations_messages` seat nor this variable is set, message sources fall back to `relations`. |
| `BRAIN_SECOND_RELATIONS_MODEL` | unset | Uploaded documents (`cmap.source.origin IS NULL`). Env fallback for the optional `relations_second` seat. When both `relations` and `relations_second` are filled, both models label every pair of names (`extract/pair_relations.py`); otherwise one call per passage runs. Ignored when POP Admin is the only model source. |
| `BRAIN_OPENAI_API_KEY` | unset | Message intake (`plan_pm_message_intake.md` step 2.4, `#607`). Optional direct OpenAI API key override for native `/v1/batches` (`llm_batch.py`) and `openai-api/*` routes in `apps/brain`; falls back to `OPENAI_API_KEY`. When both are unset, `relations_messages` logs a warning and falls back cleanly to the synchronous OpenRouter path. |
| `BRAIN_RELATIONS_BATCH_ENABLED` | `true` | Message intake (`plan_pm_message_intake.md` step 2.4, `#607`). Enables the 3-round OpenAI native `/v1/batches` path for `relations_messages` when an `openai/*` or `openai-api/*` model is seated and a direct OpenAI key is present. Set `false` to force synchronous execution. |
| `BRAIN_RELATIONS_WORKERS` | `4` | `#768`/`#861`. Workers (0-16) that only run per-source `relations` jobs, each with up to 8 parallel model calls. Passed through the Coolify compose; production raised to 12 on 2026-12-04 to clear the relations backlog on the regular model (owner request; return to batch tracked on #993) and returned from 8 to 12 on 2026-12-10 (`#768`, after the `#1241` crash fix). Keep `BRAIN_DB_POOL_SIZE` at 13 or below: the Supabase session pooler allows only 15 clients, and 24 made `/health` report `db:false` (EMAXCONNSESSION). |
| `BRAIN_DECISIONS_HELPERS` | `4` | `#520`. How many of the relations workers (0-16) take a `decisions` job when no `relations` job is ready. `0` leaves decisions to the main worker alone. Each holds one database connection at a time and pauses for questions like every job. Passed through the Coolify compose. |
| `BRAIN_MUSE_OPENROUTER_RESERVE_USD` | `6` | `#520`. The last dollars of the daily stop on Muse through OpenRouter (36), kept for new messages and answers. While Meta refuses every key, workers leave `decisions` jobs queued once only this much is left; they go on at midnight New York time, or as soon as Meta accepts calls. `0` keeps nothing back. The health panel says so beside the waiting jobs. Passed through the Coolify compose. |
| `BRAIN_PROCESS_PASS_PARALLEL` | `4` | `#520`. How many documents (1-8) of one `process_pass` run wait for the model at the same time. Other rebuild jobs wait for the run. Passed through the Coolify compose. |
| `BRAIN_RELATIONS_PRIOR_CONTEXT_ENABLED` | `false` | `#768` Step 3.3. Appends existing current map relations for the window's entities to relation-extraction prompts (ordinary, message and batched paths) as `EXISTING MAP CONTEXT (reference only — NEVER copy or quote this block)`. Quotes are still validated against the source text only. Keep `false` in production until the offline `#607` precision audit shows no false relationships pass. |
| `BRAIN_SCALEDOWN_FUNCTION_ASSIGN_ENABLED` | `false` | Message intake (`plan_pm_message_intake.md` step 2.5, `#607`). Opt-in switch for ScaleDown `/classify` business-function sorting on `origin IS NOT NULL` message sources (with 3-attempt automatic model fallback). Off by default because ScaleDown missed the step 2.5 precision/recall gates; message sources instead route `function_assign` to `BRAIN_MESSAGE_FUNCTION_MODEL` or `relations_messages` (`openai/gpt-6-luna`). |
| `BRAIN_SCALEDOWN_FUNCTION_THRESHOLD` | `0.1` | Message intake (`plan_pm_message_intake.md` step 2.5, `#607`). Minimum ScaleDown `/classify` score kept as a function weight (top 3 max) when `BRAIN_SCALEDOWN_FUNCTION_ASSIGN_ENABLED=true`. |
| `BRAIN_SCALEDOWN_FUNCTION_MULTI_LABEL` | `false` | Message intake (`plan_pm_message_intake.md` step 2.5, `#607`). Passes `multi_label=true` to ScaleDown `/classify` when enabled. |
| `BRAIN_MESSAGE_FUNCTION_MODEL` | unset | Message intake (`plan_pm_message_intake.md` step 2.5, `#607`). Optional explicit model override for message-source `function_assign`; defaults to `relations_messages` when configured so message sources never fall back to a frontier model (`L9`). |
| `BRAIN_CLICKUP_IMAGE_READING_ENABLED` | `false` | ClickUp attachments. Keep ClickUp image reading off by default per Albert's 2026-12-13 ruling. Set `true` to opt in; PDFs, Office files, ClickUp text content, and non-ClickUp uploaded images remain readable. |
| `ORDER_HISTORY_SYNC_ENABLED` | `false` | #768. Every 6 hours, reads sales orders, production orders, pick tickets and invoices (read-only, popcre/shared-db#7378) into the order process log. |
| `ORDER_HISTORY_DATABASE_URL` | unset | #768. Read-only login for the shared company database. Falls back to `DFLOW_DIRECTORY_DATABASE_URL` (same `oracle_directory_reader` login). |
| `DESIGNFLOW_JOURNEY_SYNC_ENABLED` | `true` | #768. Every 6 hours, reads DesignFlow design and licensing records (read-only, popcre/shared-db#7422) into one cited source per item-journey stage. Uses the order-history or directory database URL. |
| `BRAIN_PROCESS_MINING_ENABLED` | `false` | #768 Step 9.1. Builds the "how work really flows" view for each slice that has at least 30 complete cases. At most once per slice per 30 minutes, only when new records arrived. |

Admin actions added by Phase A (brain API, reached through the web proxy and the sources page):
`POST /sources/reread-all`, `POST /sources/{id}/reread`, `POST /jobs/retry-failed`, `POST /jobs/retry-partial-extractions`.
A source's `read_state` is one of `queued`, `reading`, `extracting`, `read`, `partial`, `failed`
(`apps/brain/brain/read/state.py`). The hourly `ensure_chain` job (`apps/brain/brain/chain.py`)
re-queues pipeline work left behind.

## Feature flags

We don't have a feature-flag service.

## Files that read configuration

- `apps/web/next.config.ts` — loads `.env.local` from the monorepo root.
- `apps/web/lib/supabase/server.ts` — `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`.
- `apps/web/app/api/teams/live/start/route.ts` — `RECALL_API_KEY`, `RECALL_BASE_URL`, `RECALL_REALTIME_WEBHOOK_URL` (admin-only helper to send a Recall bot into a Teams meeting).
- `apps/web/app/api/teams/live/recall/route.ts` — `RECALL_WEBHOOK_SECRET` (signed Recall real-time transcript webhook; runs on Vercel and records finished transcripts in the Company Map).
- `apps/web/app/api/teams/bot/messages/route.ts` — `MICROSOFT_BOT_APP_ID`, `MICROSOFT_BOT_APP_PASSWORD`, `MICROSOFT_BOT_TENANT_ID`, `RECALL_API_KEY`, `RECALL_BASE_URL`, `RECALL_REALTIME_WEBHOOK_URL` (Teams-native bot command wrapper; `@The Oracle join <meeting link>` summons the Recall listener).
- `apps/web/lib/microsoft-graph.ts` — `AZURE_*` (directory pull).
- `packages/db/src/client.ts` — `DATABASE_URL`.
- `packages/db/drizzle.config.ts` — `DIRECT_URL`.
- `packages/db/src/migrate.ts` — `DIRECT_URL` and optional `ORACLE_RUN_VECTOR_INDEXES=1`.

If you add a new env var, update:
1. `.env.example`
2. `turbo.json` → `globalEnv` array (so Turbo doesn't cache across env changes)
3. This table
4. The relevant `packages/<x>` README if behavior depends on it

## .env.local override quirk

The Claude Code harness, some Anthropic developer tools, and certain VS Code extensions inject `ANTHROPIC_API_KEY=""` (empty string) and sometimes `OPENAI_API_KEY=""` as a credential-redaction safeguard. `dotenv.config()` by default does NOT override existing process-env values, which makes the file-provided real keys silently ignored.

If you add a runner script that reads provider keys via `dotenv`, use `dotenv.config({ override: true })` to defeat this.
