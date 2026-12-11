---
issue: 1363
status: OPEN
owner: claude session "Luna via Straitly / Model Endpoints" on edge-dev4
---

# Make POP Admin AI Settings Oracle's only source for models, endpoints and keys

## 0. Business decisions only the owner can make

None. Albert decided the goal on 2026-12-11: "remove the hardcoded defaults so the screen is the only place the code looks for models, endpoints, and keys". Do not ask him to approve technical steps.

Already settled (do not re-ask):
- 2026-12-11: all Oracle Luna work goes through Straitly ("switch it EVERYWHERE in this app").
- 2026-12-11: endpoints are chosen per model, globally or per app, on the POP Admin screen ("let me choose the endpoint for each model by app, and an option to change it globally").
- 2026-12-10: Claude Sonnet must not do Oracle brain work (cost).

## 1. What this application is

The Oracle ([u2giants/theoracle](https://github.com/u2giants/theoracle)) answers employees' questions about POP Creations' work. Its Python "Brain" ([apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain)) reads ClickUp, email, Teams and attachments, extracts facts and answers questions. It runs in Coolify as `oracle-brain` (`https://oracle-brain.designflow.app`). Each pipeline job ("stage": vision, flat, relations, answer, ...) uses an AI model.

"The screen" is POP Admin AI Settings at `https://admin.designflow.app` ([u2giants/central_admin](https://github.com/u2giants/central_admin)). Its data lives in the shared POP Supabase database (ref `qsllyeztdwjgirsysgai`, schema `core`), with structure owned by [popcre/shared-db](https://github.com/popcre/shared-db).

## 2. Goal

Production Oracle must take every AI model choice, every provider endpoint (route) and every provider API key from the screen only. The single unavoidable exception is the master unlock secret `AI_KEY_ENCRYPTION_SECRET`, which Oracle needs to unseal the screen's keys.

## 3. Current state (2026-12-11 12:57 PM EST)

Live and done:
- The Model Endpoints screen tab is live on admin.designflow.app ([central_admin#22](https://github.com/u2giants/central_admin/pull/22)). The production deploy is manual: `gh workflow run ci.yml --repo u2giants/central_admin --ref main -f deploy_target=production`.
- `core.ai_model_endpoint_route` plus `core.get_ai_model_routes(app)` (service_role only) and `core.get_oracle_ai_model_routes()` / `core.get_designflow_ai_model_routes()` are live ([shared-db#7624](https://github.com/popcre/shared-db/pull/7624), [#7629](https://github.com/popcre/shared-db/pull/7629)).
- Oracle reads routes ([theoracle#1347](https://github.com/u2giants/theoracle/pull/1347), [#1351](https://github.com/u2giants/theoracle/pull/1351)). It is live through the image released by another session for [#1354](https://github.com/u2giants/theoracle/pull/1354) (see issue [#768](https://github.com/u2giants/theoracle/issues/768) "Released #1354", 10:51 AM EST).
- Data written to the shared DB today (service role, target proven as `qsllyeztdwjgirsysgai`):
  - routes for scope `oracle`: `gpt-6-luna`, `claude-haiku-5-5` and `claude-haiku-5.5` → `straitly-direct`;
  - all 7 Oracle keys copied from the live Coolify env, sealed AES-256-GCM, into `core.ai_app_provider_key` (app `oracle`): openai, anthropic, straitly, zai (GLM), subq, meta, openrouter;
  - new feature registry rows `decision`, `workflow_vision`, `message_function`;
  - assignments `embed = voyageai/voyage-4-lite` (the live value from `cmap.model_seat`) and `decision = liquid/d1.3-ultra` (live env `BRAIN_DECISION_MODEL`);
  - the openrouter pool for oracle now also allows `voyageai/voyage-4-lite` and `liquid/d1.3-ultra`.
- Pending: [shared-db#7645](https://github.com/popcre/shared-db/pull/7645) adds `core.get_oracle_ai_provider_keys()` (sealed Oracle keys for role `oracle_ai_routing_runtime`). It is queued to merge; promotion to production is automatic after merge (preview rehearsal, then production apply, ~30 min).

Not started (Oracle code): everything in §6.

## 4. What did not work / traps hit

- A hard-coded Luna→Straitly rule ([#1344](https://github.com/u2giants/theoracle/pull/1344)) was replaced by screen routes. Another session then re-added code defaults for Luna and Haiku → Straitly in `llm.py` `model_endpoint` (#1352, #1354). Those are exactly what Albert now wants removed. The screen routes above already preserve the same live behavior.
- Brain tests need PostgreSQL. Locally (no Docker) about 1,500 tests error on `DATABASE_URL`, so rely on the PR "brain tests" CI check (about 7–11 min).
- In shared-db the first `supabase/tests` failure was a runner shutdown; `gh run rerun <id> --failed` fixed it. After a failure, auto-merge silently drops, so re-run `gh pr merge <n> --auto`.
- The shared-db AI reviewer held #7624 for cross-app reads. Any new runtime RPC must take no app argument and be granted to that app's runtime role only.
- `gh run watch` and long polling are blocked by this machine's permissions. Use `gh event listen` or a background `until` loop.

## 5. Key findings (origin/main at e3c27bb5)

Where Oracle still reads AI config outside the screen:
- Keys come from env only: `apps/brain/brain/config.py` fields with helpers `openai_api_key`, `straitly_api_key`, `anthropic_api_key`, `glm_api_key`, `subq_api_key`. `settings.openrouter_api_key` and `settings.brain_meta_api_key` are read directly in `llm.py` resolve_provider/provider_chain, `embed.py:93,204`, `decisions.py:45,80` and `smoke.py`. `llm_batch.openai_batch_key` and `intake/ingest.py:71` also read keys.
- Models outside the screen:
  - `seats.py` `_effective_seats` merges the local `cmap.model_seat` (`_db_seats`) under screen seats.
  - `env_model` / `_resolve_stage` fall back to `BRAIN_*_MODEL` env.
  - `decisions.py:34-46` reads `BRAIN_DECISION_MODEL`.
  - `read/vision.py:208` reads `brain_workflow_vision_model`.
  - `function_assign.py:164` reads `brain_message_function_model`.
  - `resolve/resolve.py:181`, `glossary.py:51` and `eval/draft.py:51` read `brain_frontier_model`.
  - `api/models.py:43` and `eval/run.py:123` report env models.
  - `read/attachment_batch.py:26` hard-codes `MODEL = "gpt-6-luna"`, also used in `read/vision.py:29,203,224`.
- Endpoint defaults: the `llm.py` `model_endpoint` regex default (Luna/Haiku → Straitly). Prefix rules in `resolve_provider` only interpret the prefix of a screen-chosen model id; keep them.
- The screen stores keys sealed. Unseal with AES-256-GCM (12-byte IV, separate 16-byte tag, base64 fields `ciphertext_b64`, `iv_b64`, `auth_tag_b64`). The key is derived as in [central_admin server/src/config.ts parseEncryptionSecret](https://github.com/u2giants/central_admin/blob/main/server/src/config.ts#L40-L56): 64 hex characters → raw bytes; a base64 value that decodes to 32 bytes → raw; otherwise HKDF-SHA256(salt `pop-central-admin`, info `ai-provider-keys-v1`).
- Screen provider ids map to Oracle as follows: openai → openai key, anthropic, straitly, zai → GLM, subq, meta → `brain_meta_api_key`, openrouter.

## 6. Exact next steps

1. Wait for shared-db#7645 to reach production. Check with `gh run list --repo popcre/shared-db --limit 30` for "DB production apply ... PR7645" success. Then check that the `oracle_ai_routing_runtime` login (1Password item below) can run `select core.get_oracle_ai_provider_keys()`. You'll know it worked when it returns 7 rows.
2. In Oracle (new branch from main), make the "portal snapshot" the only production source:
   a. `shared_ai_store.read_runtime_config` also reads `core.get_oracle_ai_provider_keys()`, and `seats.py` caches the keys, unsealed with `AI_KEY_ENCRYPTION_SECRET` (`config.py` already declares `ai_key_encryption_secret`). Add the `cryptography` dependency if it is missing.
   b. Every key helper, and the direct `openrouter_api_key` / `brain_meta_api_key` reads, return the screen key when the shared DB is configured (`shared_ai_database_url` set). Read env only when no shared DB is configured (local dev and tests).
   c. When the shared DB is configured, `seats` ignores `cmap.model_seat` and every env model. Stages missing on the screen get no model; fail loudly, with no fallback.
   d. Add stages `decision`, `workflow_vision`, `message_function` to `STAGES`. `decisions.py`, `vision.py` and `function_assign.py` use `stage_model(...)`; when `message_function` is empty, use `flat`.
   e. Replace frontier-model uses. `resolve.py` → `stage_model('resolve')`. For `glossary.py` and `eval/draft.py`, pick the closest stage, `reports`, and note the choice on #1363.
   f. Delete the Luna/Haiku regex default in `llm.py` `model_endpoint` and the `attachment_batch.MODEL` constant (use the bare id of `stage_model('vision')`).
   g. Update tests. Prefer a fixture that injects a fake screen snapshot (seats, routes, keys) over env vars. The suite uses about 319 env/key references across 50 files; keep the env path working when no shared DB is configured, so most tests still pass unchanged.
   You'll know it worked when PR "brain tests" passes and `grep -n "luna\|haiku" apps/brain/brain/llm.py apps/brain/brain/read/attachment_batch.py` shows no routing defaults.
3. Release. Follow [docs/deployment.md](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md): claim the release slot on #768, drain, wait for 0 running jobs, pin the image, deploy, check health, undrain. First add `AI_KEY_ENCRYPTION_SECRET` to the Coolify `oracle-brain` env from the 1Password item below; this is the only AI setting left in env. You'll know it worked when `/health` returns ok and a synthetic call works on each provider.
4. Remove the now-unused AI env vars from Coolify (`*_API_KEY` for AI providers and `BRAIN_*_MODEL`). Restart, then prove the live attachment read, an answer and the decision path still work. You'll know it worked when health is ok, the provider calls succeed and the Coolify env has no AI keys or models.
5. Post counts-only proof on #1363 and close it. Delete this file in the same PR.

## 7. Constraints

- Follow AGENTS.md. Use PRs to main, and merge them yourself (`ai-gh pr merge <n> --auto --squash`). Commits carry the Co-Authored-By trailer.
- Shared-db structure changes go only through popcre/shared-db: claim with `node scripts/check-dispatch-collision.mjs --reserve-version --future-minutes 30`, open a PR, and promotion is automatic. Rows in `core.ai_*` are app/admin data and may be written with the service role after proving the target.
- Never print key values; inject them only through 1Password `op_run`.
- Production releases need the drain procedure. Always confirm undrain.
- Keep the embedding model as is (`voyageai/voyage-4-lite`, 1024 dimensions); changing it breaks stored vectors.

## 8. Access (1Password vault `vibe_coding`)

- Shared DB service role: "Supabase Runtime Keys - shared POP database (production)", field `SUPABASE_SERVICE_ROLE_KEY`.
- Oracle routing login: "Supabase DB login oracle_ai_routing_runtime - shared POP database (production, Oracle AI routing)"; pooler `aws-1-us-east-1.pooler.supabase.com:6543`.
- Master unlock secret: "POP Admin Portal - Key Encryption (production)", field `AI_KEY_ENCRYPTION_SECRET`.
- Coolify deploy token: "Coolify API token - Oracle deploy - release sessions only (theoracle)"; app uuid `uge6pfm4qapktivto4981mtg`; API `http://100.66.37.58:8000/api/v1`.
- Brain token: "Oracle Brain shared token - The Oracle (BRAIN_SHARED_TOKEN)".

## 9. Risks

- If the shared DB is unreachable when Oracle starts, Oracle has no models or keys and AI work stops. This is the accepted cost of a single source (decided 2026-12-11). Keep the last good values in memory between refreshes.
- Another session (ClickUp attachments, issue #768) is actively changing routing and releasing. Check #768 for a claimed release slot before draining.
