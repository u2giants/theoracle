---
summary: "AGENTS.md section 9: Oracle v4 production services, data stores, identity, and cutover status."
kind: living
status: current
read-when: asking what runs where, or adding or changing a runtime service
---

<!-- Privacy rendering: infrastructure references are non-executable publication placeholders. Original Git blob 54e0d84ebd77240e6a923d120260e36033d21121 at ab73ef791ad48f187fa5d2998428aec99ce6bd82; exact originals are retained in the #27 private custody archive. No obligations, authority, timing or acceptance are changed. -->
<!-- Moved verbatim from AGENTS.md (issue #22). AGENTS.md is the router. -->

## 9. Container and service inventory

Production runs Vercel, Coolify, dedicated Ashburn Postgres 18.7, DigitalOcean Spaces and direct Microsoft Entra OIDC.

| Service | Purpose | Source |
| --- | --- | --- |
| Vercel | Next.js web app, operational screens and read-only MCP tools | `apps/web` |
| `oracle-api` | FastAPI, operational answers and evidence access | `apps/brain/deploy/compose.coolify.yaml` |
| `oracle-worker` | Collection, indexing, analytics and release readiness | `apps/brain/deploy/compose.coolify.yaml` |
| Ashburn Postgres | Operational data, restricted evidence access, and retained sources | `ops` and retained `cmap` tables |
| DigitalOcean Spaces | Source files and attachments | `SpacesStorage` |
| Microsoft Entra | Direct employee sign-in and Teams integration | OIDC and Microsoft Graph |

The API and worker share an image and have separate connection pools. The cutover removes the FalkorDB service from both compose definitions. The retired `cmap` GraphRAG tables are the scope of the opt-in Stage 8.3 drop. The retired Supabase project remains pending Q47.

See the [paired live acceptance record](../verification/2026-12-31-ops-greenfield-live-proof.md) and the [cutover plan](../../plan_oracle_greenfield_operational_brain.md#status--read-this-first).
