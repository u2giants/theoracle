---
summary: "Deploy and release path as it exists today: runtime targets, release flow, migrations, brain image, verification and rollback."
kind: living
status: current
read-when: changing deployment, CI, release steps or rolling back
---

<!-- Privacy rendering: infrastructure references are non-executable publication placeholders. Original Git blob 6c7f33f50901b0f10bd7ce5b9c91a27161707487 at ab73ef791ad48f187fa5d2998428aec99ce6bd82; exact originals are retained in the #27 private custody archive. No obligations, authority, timing or acceptance are changed. -->
# Deployment

This file describes the current deploy and release path that exists in the repo today.

## Runtime targets

| Target | What runs there | Source of truth |
|---|---|---|
| Vercel project `prj_rP6Jlima7iK1paffEPhLqxlswGsC` | `apps/web` | `vercel.json`, GitHub integration |
| Coolify service `oracle-brain` | `apps/brain` (Company Map brain), image `ghcr.io/u2giants/theoracle-brain` | `.github/workflows/brain-image.yml`, Coolify `BRAIN_IMAGE_TAG` |
| Supabase project `PRIVATE_REFERENCE_SHA256_9190ea2866aa7bf92e2806946d58e5728957851544cade4e900fa8436872652d` (`theoracle`, N. Virginia) | Postgres, Auth, Storage, Realtime | `.env.local` / runtime env + Supabase dashboard |

## Current release flow

### Web app

1. Push to `main`.
2. GitHub Actions runs `.github/workflows/pr-check.yml` (build + verify guards + migration-drift check) for visibility.
3. Vercel builds using `vercel.json`. The `buildCommand` runs the static verify guards **before** the web build, so a guard failure (or a build failure) fails the Vercel build and **blocks the deploy** — the previous production deployment stays live. This is the hard deploy gate; it lives in Vercel's own build, not in a separate CI deploy step.
4. Vercel deploys the Next.js app only if that build succeeds.

`vercel.json` is part of the deploy contract:

```json
{
  "$schema": "https://openapi.vercel.sh/vercel.json",
  "framework": "nextjs",
  "buildCommand": "pnpm run build:vercel",
  "installCommand": "pnpm install --frozen-lockfile",
  "outputDirectory": "apps/web/.next"
}
```

`build:vercel` runs the production web build. Keeping `vercel.json` short is required because Vercel rejects `buildCommand` values over 256
characters. `verify:vercel-contract` enforces that limit and the delegation in CI.

Browser protection headers for every reply are set in `apps/web/lib/security-headers.ts`, loaded by `next.config.ts`, and
nowhere else. Only Oracle itself may show Oracle in a frame; to allow another POP application, add its address to
`frame-ancestors` and remove `X-Frame-Options`.

### Brain service

Every `apps/brain` change merged to `main` publishes `ghcr.io/u2giants/theoracle-brain:<sha>` and `:latest`
via `brain-image.yml`. Coolify deploys the tag named in its `BRAIN_IMAGE_TAG` variable; that deploy is a
separate action. Oracle 2 and the old Trigger.dev workers were removed in #398 (2026-11-04).

Verified pin procedure (2026-11-12): the image tag is the **bare full commit sha** (the workflow tags
`ghcr.io/u2giants/theoracle-brain:${{ github.sha }}`, no `sha-` prefix). Pin with the scoped deploy key
(vault item `Coolify API token - Oracle deploy - release sessions only (theoracle)`): `PATCH
/applications/<uuid>/envs` with only `key`/`value`/`is_preview`/`is_multiline`/`is_literal` (the API
rejects `uuid`, `is_secret`, `is_build_time`), then `POST /deploy?uuid=<uuid>`.

Release steps (updated 2026-12-01 with the durable worker drain switch in `cmap.worker_setting`):

> **Auth note for `/worker/drain`:** `GET` and `PUT /worker/drain` use `admin_or_service`. Direct calls to
> the Brain service (`https://oracle-brain.designflow.app/worker/drain`) accept `x-brain-token` alone
> (service auth, `updated_by: "service"`) or `x-brain-token` plus an admin's `x-user-id`. Calls sent
> through the Next.js proxy (`https://oracle.designflow.app/api/brain/worker/drain`) always inject the
> signed-in user's `x-user-id`, so the proxy path requires an active admin employee (`is_admin = true`)
> and rejects non-admins (`403`); token-only service calls cannot go through `/api/brain/*`.

1. **Drain (`PUT /worker/drain`):** send `PUT https://oracle-brain.designflow.app/worker/drain` with
   `x-brain-token` and `{"draining": true, "reason": "<release reason>", "owner": "<release id>"}`; reuse the same `owner` on every later drain call. A drain held by another owner returns `409` (use `"force": true` only to clear a drain whose owner is confirmed dead) (or call `/api/brain/worker/drain`
   as a signed-in admin). Confirm `200` with `"draining": true`. This pauses the main-lane scheduler and
   stops `run_worker` from claiming `queued` jobs on every lane while letting any already-running job finish.
   External enqueuers and failed-job retries can still write `queued` rows while drained; they wait safely
   in `cmap.job`.
2. **Confirm no in-flight jobs (`GET /worker/drain`):** poll `GET https://oracle-brain.designflow.app/worker/drain`
   (`x-brain-token`) until `running == 0` (no `cmap.job` rows are actively executing in the live container).
   **Do not gate on `queued == 0` / `active_total == 0`**: new uploads, Teams/interview messages, manual
   rebuilds, and retries can keep `queued` > 0 even when workers are idle. If a previous crash left a stale
   `running` row, `requeue_orphans` puts back jobs whose process gave no sign of life for 2 minutes
   (`cmap.worker_process`), first `ORPHAN_GRACE_SECONDS` (180 s) after boot, also while drained, or verify directly in `cmap.job` that no live worker has an
   in-flight job before proceeding. Never redeploy while a live worker still has a `running` job in flight.
3. **Pin `BRAIN_IMAGE_TAG`:** `PATCH /applications/<uuid>/envs` on the private Coolify control plane
   (`http://100.66.37.58:8000/api/v1`) with `is_preview: false` and the bare full commit SHA.
4. **Deploy:** `POST /deploy?uuid=<uuid>` and wait for the deployment to finish healthy.
5. **Verify new deployment before undraining:** check `GET https://oracle-brain.designflow.app/health`
   returns `{"ok":true,"db":true,"graph":true}` (`ok` and `db` must be `true`; `graph` is advisory) AND
   verify `GET https://oracle-brain.designflow.app/worker/drain` (`x-brain-token`) returns `200` with
   `"draining": true` (drain persists across restarts in `cmap.worker_setting`; `404` means old code is
   still serving) alongside any route or behavior added by the release.
6. **Undrain (`PUT /worker/drain`):** only after Step 5 passes, send `PUT https://oracle-brain.designflow.app/worker/drain`
   (`x-brain-token`) with `{"draining": false, "owner": "<release id>"}` using the same release ID as Step 1.
   Confirm the response shows `"draining": false`.
7. **Confirm resumed:** poll `GET /worker/drain` (or `cmap.job`) to verify queued and scheduled jobs
   resume claiming and running.

> **A drain outlives the session that set it.** If release tooling dies after Step 1 (a script crash, a
> killed tool call), the drain stays on: on 2026-12-09 every worker lane sat drained from 12:34 AM to
> 11:41 AM EST after a release script died before Step 6. Whoever drained must confirm `GET /worker/drain`
> shows `"draining": false` before ending the session, even when the release itself failed.

#### Reading the Brain's log

Coolify's log view shows only the running container's last 10,000 lines (minutes when busy), and a release deletes
it. So the Brain also keeps a **cleaned copy for seven days** (today and the six before), across releases, on the volume `oracle-brain-logs`
(#2601, `apps/brain/brain/kept_log.py`). Read it with the 1Password credential **Oracle intake cost log reader -
production (read only)**, which opens the log routes and nothing else. Never use the deploy key for this.

`GET https://oracle-brain.designflow.app/logs` answers `{"matched": <count>, "lines": [<newest lines>]}`:

| Parameter | Meaning |
|---|---|
| `since`, `until` | Times with a zone, e.g. `2026-12-25T09:00:00-05:00`. Default: the last hour |
| `contains` | Exact text to look for, e.g. `job claim failed` |
| `limit` | How many lines to return, 0 to 10,000 (default 200). `matched` counts them all; `0` only counts |

```bash
export READER='op://vibe_coding/ipvk4frwhlsti4xeqybj6y6wom/password'
op run -- bash -c 'printf "header = \"Authorization: Bearer %s\"\n" "$READER" | curl -sS -K - -G \
  https://oracle-brain.designflow.app/logs --data-urlencode "since=2026-12-25T09:00:00-05:00" \
  --data-urlencode "contains=job claim failed" -d limit=50'
```

- Times in the lines are UTC. Days change at midnight UTC.
- **Kept:** the Brain's own lines, with their fixed wording, numbers, ids, model and stage names, error types and
  codes, and the file and line of an error. A library's warning keeps only its file, line and error type, because its
  wording cannot be checked.
- **Left out:** every other text value, shown as `<left out>`, including all error messages, which can quote a document
  or a person. Put anything a reader must see in the line's fixed wording, or log it as a number, id or code word;
  never build the wording from data (no f-strings; a test refuses it).
- **Limit:** a value that is one lowercase word is kept, because it looks like a code word. Never log a person's,
  company's or document's name, in any form.
- **Not in it:** plain web requests, and a crash before the Brain starts. For those use Coolify's view.
- A day stops at 500 MB, and its last line then says `kept log is full`. The repository is public: post counts, not lines.

### Database

Database migrations are also manual today:

```bash
pnpm db:migrate
```

Run migrations before pushing code that depends on them.

To keep `pnpm db:migrate` reliable, **never apply a generated
`packages/db/migrations/0NNN_*.sql` outside this runner** (no Supabase MCP
`apply_migration`, no SQL editor, no `drizzle-kit push`). Doing so creates a
journal-vs-reality drift that makes the runner refuse to start. See
`CLAUDE.md` → "Drizzle journal hygiene" for the rule and reconciliation steps
if drift is ever suspected. One such drift was reconciled on 2026-05-28
(migration `0006_magical_revanche` had been applied without a journal row).

Another drift was reconciled on 2026-06-26 for
`0007_tricky_charles_xavier.sql`. Production already had the generated schema
objects (`claim_translations`, `claims.source_lang`, and `employees.locale`),
but the journal hash did not match the checkout hash used by CI. The journal row
was updated only after verifying those objects existed in current prod. If this
recurs, verify schema reality first, then reconcile the journal to the hash
reported by `pnpm db:check-drift`; do not blindly replay generated migrations
against prod.

Local `C:\repos\oracle\.env.local` was still confirmed on 2026-06-26 to point
at `oracle.old` (`PRIVATE_REFERENCE_SHA256_653f9df957f0c83b86b981047af863c26ed0d6834d758d4d335113fdba99c74b`). For current prod migrations from a
local shell, override `DIRECT_URL`/`DATABASE_URL` with the 1Password item
`Supabase DB Direct URL - The Oracle (CURRENT PROD, theoracle,
PRIVATE_REFERENCE_SHA256_9190ea2866aa7bf92e2806946d58e5728957851544cade4e900fa8436872652d)` field `oracle_session_pooler` before running:

```powershell
$env:DIRECT_URL = op read "op://vibe_coding/qcuyabwseaptvuzvtjejffi2ou/oracle_session_pooler"
$env:DATABASE_URL = $env:DIRECT_URL
corepack pnpm --filter @oracle/db migrate
```

Use `corepack pnpm --filter @oracle/db migrate` rather than root
`corepack pnpm db:migrate` if the elevated/local environment lacks a plain
`pnpm` binary on `PATH`; the root script delegates to bare `pnpm`.

## CI workflows that currently exist

None of these deploys:

- `pr-check.yml` — Vercel contract guard, production `@oracle/web` build, DB guards, fresh-database
  migration gate, and the advisory Drizzle journal drift check (`PROD_DIRECT_URL`; skips if absent).
  Its separate "web tests" job runs every web unit test (`*.test.ts` under `apps/web/lib` and
  `apps/web/tests`) and the web lint. It is advisory: never add it to the required checks.
- `task-gates.yml` — task-classification policy gate.
- `brain-ci.yml` — brain service tests. **"brain tests" is a required check on `main`** (ruleset
  "Require brain tests", no bypass, since 2026-12-13; auto-merge enabled). The review fixer had merged
  [#1429](https://github.com/u2giants/theoracle/pull/1429) before its tests finished, breaking live retraction and
  email collection. Keep the check reporting on every PR: filter paths in its scope job, never in `on:`.
  The tests run in three "brain test share" jobs; "brain tests" is the last job and is red unless every
  share succeeded, so until they finish it is not listed yet. Require only "brain tests".
- `brain-image.yml` — builds the brain image on PRs; publishes to GHCR on `main`. Each commit on `main` builds on its own, so a newer merge never cancels an older build (#768); builds can finish out of order, so always release a commit SHA, never `:latest`.
- `ai-review.yml`, `review-fixer.yml` — advisory AI review and its fixer.

There is no checked-in workflow for DB migrations.

Brain CI retires fixes whose source changes through the advisory stale-fixes job on same-repository pull request runs outside Dependabot and on merge-group runs. It runs the trusted ai-devops main script independently of the required brain tests. The scheduled review-fixer sweep handles fixes whose source has merged.

Evidence: apps/brain/tests/test_review_fixer_workflows.py

<!-- kb-decision {"id":"oracle.oracle-stale-review-fix-cleanup-oracle-stale-review-fix-cleanup","kind":"incident","scope":"oracle-stale-review-fix-cleanup","authority":"application","date":"2026-12-28","status":"settled","source":"docs/deployment.md#ci-workflows-that-currently-exist","terms":["stale-fixes","review-fixer","Brain CI"],"bindings":[],"includes":["Brain CI retires fixes whose source changes through the advisory stale-fixes job on same-repository pull request runs outside Dependabot and on merge-group runs. It runs the trusted ai-devops main script independently of the required brain tests. The scheduled review-fixer sweep handles fixes whose source has merged."],"excludes":[],"exception_to":[],"supersedes":[]} -->

## Environment management

Runtime env vars currently live in:

- Vercel project environment settings
- Coolify service environment (brain)
- local `.env.local`

Use `docs/configuration.md` for the exact variable list.

### Supabase project cutover checklist

The production Supabase project moved on 2026-06-20 from Ohio project `PRIVATE_REFERENCE_SHA256_653f9df957f0c83b86b981047af863c26ed0d6834d758d4d335113fdba99c74b` (`oracle.old`) to N. Virginia project `PRIVATE_REFERENCE_SHA256_9190ea2866aa7bf92e2806946d58e5728957851544cade4e900fa8436872652d` (`theoracle`). For any future Supabase project move, verify all of these surfaces before declaring the cutover complete:

1. Runtime envs: `.env.local`, Vercel Production/Preview/Development, the Coolify brain service, and GitHub Actions secret `PROD_DIRECT_URL` all point at the new Supabase ref/pooler and use new anon/service-role keys.
2. Supabase Auth: site URL, redirect allow list, Google provider, Azure provider, and SMTP config are present on the new project. For Microsoft SSO, add the new `https://<ref>.supabase.co/auth/v1/callback` redirect URI in Entra and create/update only the Supabase-specific client secret with `az ad app credential reset --append`.
3. Supabase Storage: copy both Storage metadata rows and object bytes for `company_documents`, then verify downloads from the new project.
4. Platform integrations: move the Supabase.com Vercel integration and Supabase.com GitHub integration to the new Supabase project in the Supabase dashboard. The Vercel Marketplace integration may inject `SUPABASE_*` and `POSTGRES_*` variables, but this app still reads `NEXT_PUBLIC_SUPABASE_*`, `SUPABASE_SERVICE_ROLE_KEY`, `DATABASE_URL`, and `DIRECT_URL`.
5. Brain service: confirm the Coolify `oracle-brain` env references the new project.
6. Recall.ai: dashboard webhooks are not expected for live transcripts; realtime endpoints are configured per bot at create time. Still verify Vercel has `RECALL_API_KEY`, `RECALL_WEBHOOK_SECRET`, `RECALL_BASE_URL=https://us-east-1.recall.ai`, and `RECALL_REALTIME_WEBHOOK_URL=https://oracle.designflow.app/api/teams/live/recall`.
7. Deploy/redeploy: Vercel env changes require a new production deployment. Coolify env changes require a brain redeploy.

Unknowns to verify through dashboards when CLI/API cannot expose them: the Supabase.com Vercel integration attachment, Supabase.com GitHub integration settings, and GitHub App installation state.

## Rollback

### Web

- Use the Vercel dashboard to promote a previous deployment.

### Brain

- Set Coolify `BRAIN_IMAGE_TAG` back to the previous image SHA and redeploy.

### FalkorDB graph stores (hetz / Coolify)

- Follow `docs/implementation/falkordb-coolify-deploy-plan.md` §10 (stop, then delete each role's service with volumes kept).
- [x] DNS record `oracle-graph.designflow.app` was removed on 2026-12-24 (u2giants/theoracle#2016).

### Database

- There is no automatic rollback.
- Ship a compensating migration if a schema/data change must be reversed.
- **Source workflow maps are versioned, not overwritten.** A new run supersedes the previous map for a
  document; nothing is deleted and every version stays addressable by id. To make an older map active
  again, set the current one to `status = 'superseded'` FIRST, then clear the older one's
  `superseded_by_map_id` and restore its status. The partial unique index
  `source_workflow_maps_active_source_hash_unique` allows only ONE non-superseded map per document and
  source content hash, so promoting before demoting is rejected. Do the swap in one transaction, check
  preconditions inside it, and assert exactly one active map before committing. This is a production
  data write: it needs the owner to name the exact map and action.

## Teams transcript ingestion (Microsoft Graph)

The Graph transcript webhook and its workers were removed in #398 (2026-11-04). Meeting transcripts
now reach the Company Map through Recall (below).

## Teams live participation (Recall.ai)

Live meetings use a Recall.ai meeting bot.

Deploy pieces:

1. **Recall dashboard (one-time):** obtain `RECALL_API_KEY` from the workspace API keys page. Create a workspace verification secret if one does not yet exist; the value starts with `whsec_`. POP Creations workspace is US East (N. Virginia) — use `https://us-east-1.recall.ai` as the base URL.
2. **Vercel env:** `RECALL_API_KEY`, `RECALL_BASE_URL`, `RECALL_WEBHOOK_SECRET`, `RECALL_REALTIME_WEBHOOK_URL=https://oracle.designflow.app/api/teams/live/recall`.
3. Deploy web. An admin can then `POST /api/teams/live/start` with `{ "meetingUrl": "...", "provider": "elevenlabs_streaming" }` (fallback provider `"assembly_ai_v3_streaming"`).

`/api/teams/live/recall` verifies the Recall signature and, when Recall reports a finished transcript
(`transcript.done` or `bot.done`), records it in the Company Map as a `transcript` source.

### Add Oracle from Teams

To make this feel native in Teams, use the Microsoft Bot Framework wrapper at `apps/web/app/api/teams/bot/messages/route.ts` and the Teams app manifest template at `apps/web/teams-app/oracle/manifest.template.json`.

Current production state (2026-06-09):

- Azure subscription: `37077c95-ea53-4a19-8380-f3f48f0cc75d` (`paygo for teams Oracle bot`)
- Resource group: `rg-oracle-teams-bot`
- Azure Bot resource: `theoracle-popcre-teams-bot`, SKU `F0`, `msaAppType=SingleTenant`
- Messaging endpoint: `https://oracle.designflow.app/api/teams/bot/messages`
- Teams channel: enabled
- Teams organization app: `The Oracle`, Teams app id `17ccd7a1-b90b-428c-9966-33e7fb832923`, external id `850b2963-3583-4af9-bf18-84985ecbcf03`
- App availability: everyone; installed for Albert on 2026-06-09

If rebuilding from scratch:

1. **Azure Bot registration:** create a single-tenant bot whose Messaging endpoint is `https://oracle.designflow.app/api/teams/bot/messages`, then enable the Microsoft Teams channel.
2. **Vercel env:** set `MICROSOFT_BOT_APP_ID`, `MICROSOFT_BOT_APP_PASSWORD` and `MICROSOFT_BOT_TENANT_ID` (required in production).
3. **Teams app package:** copy `manifest.template.json`, replace `REPLACE_WITH_MICROSOFT_BOT_APP_ID` and `REPLACE_WITH_TEAMS_APP_ID`, add Teams PNG icons (`outline.png`, `color.png`), zip the three files, then upload/approve it in Teams Admin Center.
4. **App availability/install:** verify `Get-M365TeamsApp -Id 17ccd7a1-b90b-428c-9966-33e7fb832923` shows `IsBlocked=false` and `AvailableTo.AssignmentType=Everyone`. Install for a user/group with `Update-M365TeamsApp` if it does not appear in the user's Apps view after propagation.
5. **User flow:** in Teams, add **The Oracle** to the meeting/chat. Type `@The Oracle join <Teams meeting link>`. In meeting scope, plain `@The Oracle join` may work if Teams exposes the join URL through meeting context; otherwise the bot asks for the link.

## Operational notes

- SSH is not part of the normal release workflow.
