---
summary: How to read secrets from the vibe_coding 1Password vault through the MCP server or the op CLI, with secret-reference format.
kind: ops
status: current
read-when: "a task needs a secret, an op:// reference or 1Password setup"
---

<!-- Privacy rendering: infrastructure references are non-executable publication placeholders. Original Git blob 97dcebd3a2a33fe04b522ba4ec946c8172e000fc at ab73ef791ad48f187fa5d2998428aec99ce6bd82; exact originals are retained in the #27 private custody archive. No obligations, authority, timing or acceptance are changed. -->
# Using 1Password in this repo

Two ways to pull secrets from 1Password instead of hardcoding them:

- **1Password MCP server** — lets AI coding agents (Claude, Codex, etc.) read and manage 1Password items through tools.
- **`op` CLI** — lets humans, scripts, and CI read secrets and inject them into environment variables.

Both authenticate with a **1Password Service Account token** and use **secret references** of the form `op://vibe_coding/<item>/<field>`.

> **Use the `vibe_coding` vault — and only `vibe_coding`.** It is the single vault every project and service account here uses; the service account can't see any other vault. All secret references must start with `op://vibe_coding/...`. Don't create or reference other vaults.

> **Never commit secrets.** Store them in the `vibe_coding` vault in 1Password and reference them with `op://vibe_coding/...`. Keep real `.env` files out of git.

## 1. 1Password MCP server (for AI clients)

`@u2giants/1password-mcp` is an MCP server that exposes 1Password tools to MCP-compatible clients (Claude Desktop, Claude Code, VS Code, OpenAI Codex, etc.).

Add it to your client config (example for Claude Desktop / Claude Code / VS Code):

```json
{
  "mcpServers": {
    "1password": {
      "command": "npx",
      "args": ["-y", "@u2giants/1password-mcp"],
      "env": {
        "OP_SERVICE_ACCOUNT_TOKEN": "<your-service-account-token>"
      }
    }
  }
}
```

OpenAI Codex (TOML), referencing an env var instead of storing the token in config:

```toml
[mcp_servers."1password"]
command = "npx"
args = ["-y", "@u2giants/1password-mcp"]
env_vars = ["OP_SERVICE_ACCOUNT_TOKEN"]
```

Once connected, the agent has tools including:

- `vault_list`, `item_list`, `item_lookup`, `item_get` (the service account only sees the `vibe_coding` vault)
- `password_read` (read a secret by `op://vibe_coding/...` reference or vault/item id)
- `password_create`, `password_update`, `password_generate`, `password_generate_memorable`
- `item_edit`, `item_delete`, `item_archive`, `note_create`

Create and read everything in the `vibe_coding` vault.

Source & full docs: https://github.com/u2giants/1Password-MCP (npm: `@u2giants/1password-mcp`).

## 2. `op` CLI (for humans, scripts, and CI)

Install the 1Password CLI (`op`): https://developer.1password.com/docs/cli/get-started/

Authenticate. For automation, use a Service Account token:

```bash
export OP_SERVICE_ACCOUNT_TOKEN="<your-service-account-token>"   # macOS/Linux
```
```powershell
$env:OP_SERVICE_ACCOUNT_TOKEN = "<your-service-account-token>"   # Windows PowerShell
```

(Interactive desktop users can instead run `op signin`.)

Common commands (always against the `vibe_coding` vault):

```bash
# Read a single secret to stdout
op read "op://vibe_coding/<item>/<field>"

# List items in the vibe_coding vault
op item list --vault vibe_coding
op item get "<item>" --vault vibe_coding

# Run a command with secrets injected as env vars (values never touch disk)
op run -- <your-command>

# Fill a template: .env.tpl contains FOO=op://vibe_coding/item/field
op inject -i .env.tpl -o .env
```

Use `op://vibe_coding/...` references in committed templates (e.g. `.env.tpl`) and resolve them at runtime with `op run` / `op inject`, so real secret values never land in git.

### Secret reference format

```
op://vibe_coding/<item>/<field>
op://vibe_coding/<item>/<section>/<field>
```

## 2a. Trigger.dev deploy credential (retired)

Oracle stopped using Trigger.dev in #398 (2026-11-04). Nothing in this repo needs this credential.

| Item title | What it is for | Important caution |
|---|---|---|
| `Trigger.dev Personal Access Token (management)` (item id `ylzcsfbhmjyzjy65mnu6uxw67e`) | Trigger.dev account PAT for CLI deploys and management-API reads; fields `Personal Access Token - admin level` / `- owner level`. | Read only with `op read` into the command environment (the parentheses in the title break `op://` references, so use the item id); never print, paste, or log it. |

`op://` references reject titles containing parentheses (this item and the §3 items
alike), so address such items by item id and field label, e.g. the PAT above or
`op://vibe_coding/qcuyabwseaptvuzvtjejffi2ou/oracle_session_pooler` in
`docs/deployment.md`; `op item get "<title>"` still works by title.

## 3. Oracle items created during the 2026-06-26 AI session

These item titles are intentionally searchable. They contain notes about where the
values came from, what they are for, and whether they are safe for current
production use. Do not copy values into docs or commits.

| Item title | What it is for | Important caution |
|---|---|---|
| `Supabase DB Direct URL - The Oracle (CURRENT PROD, theoracle, PRIVATE_REFERENCE_SHA256_9190ea2866aa7bf92e2806946d58e5728957851544cade4e900fa8436872652d)` | Current production Postgres connection strings, including the `oracle_session_pooler` field used for migrations from local scripts. | Use this for prod migrations. The direct host may be IPv6-only from local Windows; prefer `oracle_session_pooler`. |
| `Supabase DB Direct URL - The Oracle (oracle.old, PRIVATE_REFERENCE_SHA256_653f9df957f0c83b86b981047af863c26ed0d6834d758d4d335113fdba99c74b)` | Previous Ohio Supabase project DB URL. | Historical / old project. Do not use for current prod migrations. |
| `Supabase Runtime Keys - The Oracle (oracle.old local .env.local)` | Supabase URL, anon/publishable key, and service-role key currently present in local `.env.local`. | These point at `oracle.old`, not current prod. Useful for reconstructing local env or understanding why local commands target the old project. |
| `OpenRouter API Key - The Oracle (local .env.local)` (item `62ieeyycs4ierflalbbbt5pq5i`) | Existing funded Oracle OpenRouter key, matching Vercel; catalog enrichment and explicitly admitted isolated original reading / holistic processing. | Inject `op://vibe_coding/62ieeyycs4ierflalbbbt5pq5i/OPENROUTER_API_KEY` directly. Stored quotation marks were corrected 2026-10-11; no trimming needed. OpenRouter credit is separate from direct OpenAI. See the current provider-processing registration before company calls. |
| `Trigger.dev Secret Key - The Oracle (local .env.local)` | Local Trigger.dev project/secret values for Oracle worker debugging. | Retired: the workers were removed in #398 (2026-11-04). |
| `Vercel OIDC Token - The Oracle (local .env.local)` | Vercel token found in local `.env.local`, useful for debugging local Vercel auth/status checks. | May be ephemeral. Prefer Git/Vercel integration for normal web deploys. |

Future sessions should use MCP or `op` to read these items by title and should
avoid creating duplicate secret notes unless a value is demonstrably missing or
has a materially different scope.

## 4. Non-credential Oracle files & notes moved out of 1Password (2026-12-21)

Per the 2026-12-21 owner ruling, **1Password is strictly for credentials** —
never file storage, backups, non-secret reference notes, or handoffs. Items
previously stored in 1Password were moved here:

- **Coolify `/envs` plaintext exposure guardrail:**
  [`docs/coolify-envs-api-plaintext-warning.md`](coolify-envs-api-plaintext-warning.md)
  (short warning is also folded directly into both Coolify API token items).
- **Native-v2 recovery zips (reconstructed & SHA-256 verified):**
  `Dropbox/ai/oracle-private/native-v2-recovery/`
  - `oracle-native-v2-job6714d4ed-source9b67a703d60b-27c8e9eac33201be.zip` (191,511 bytes, 70 files)
  - `oracle-native-v2-job6714d4ed-source9b67a703d60b-e2fe7d6b5ec86a5d.zip` (80,915 bytes, 21 files)
- **Independent #768 auditor record (`AUDITOR ONLY`):**
  `Dropbox/ai/oracle-private/oracle-768-auditor-record/`
- **Closed October `edge-dev3` continuation/closeout indexes & November Coolify logs:**
  `Dropbox/ai/private-archives/from-1password-notes/` (indexed by
  `Dropbox/ai/private-archives/1password-notes-migration-manifest-2026-12-21.json`).
