---
summary: "Start the Oracle evidence refactor on #768 with a private replay and independent truth set."
kind: handoff
status: OPEN
read-when: "Implementing the Oracle evidence refactor or checking acceptance across email and order tracing."
issue: 768
owner: codex/oracle-integrity-plan
---

# Oracle evidence refactor

## 0. Owner decisions

None. Use recorded business evidence. Missing receipt is unknown. Technical choices belong to the implementation lead.

## 1. Application

[Oracle](https://oracle.designflow.app) answers POP employees from company records. Its [service inventory](https://github.com/u2giants/theoracle/blob/main/docs/agents/09-container-and-service-inventory.md) covers Vercel, Coolify, Supabase and the graph.

## 2. Purpose

Albert wants reliable advice from idea through customer receipt. This session wrote the [implementation plan](../plan_oracle_evidence_refactor.md). Two completed read-only checks covered the web display and Brain trace. GLM independently challenged the filtering sequence. No helper owns unfinished changes.

## 3. State

Documentation only on codex/oracle-integrity-plan based on abee4959. Verify landing at [main](https://github.com/u2giants/theoracle/blob/main/plan_oracle_evidence_refactor.md) and [#768](https://github.com/u2giants/theoracle/issues/768). All implementation steps open. No deployment or live measurement in this session. [§5](../plan_oracle_evidence_refactor.md#5-current-state-and-evidence) distinguishes historic counts from current unknowns.

## 4. Dead ends

The most recent reply can omit earlier facts. Unchecked filtering compounds loss. Internal answer support disagreed with [external checks](https://github.com/u2giants/theoracle/issues/768#issuecomment-7604817053). Another graph or more training cannot reconnect falsely pooled orders. Preserve the controls in §§7–8.

## 5. Root causes

[Mail updates](https://github.com/u2giants/theoracle/blob/1f957e42/apps/brain/brain/intake/graph_mail.py#L185-L217) can leave rejected threads stale. [Retraction](https://github.com/u2giants/theoracle/blob/1f957e42/apps/brain/brain/intake/retract.py#L301-L332) uses shared IDs. [Trace completion](https://github.com/u2giants/theoracle/blob/1f957e42/apps/brain/brain/item_trace.py#L310-L319) accepted three synthetic order lines together without receipt. See §6 for remaining code anchors.

## 6. Next steps

1. Reconcile #768 owners and read plan STATUS. Complete A1 when the replay manifest reproduces counts.
2. Freeze A2 independently. B1 and B4 can start after A1. Verify copy deletion and false-order tests fail before repair and pass afterward.
3. Continue §9 in dependency order. Close only with §10 proof and §13 live verification. Preserve this handoff until successor conditions hold.

## 7. Constraints

Use new scoped worktrees, no direct main pushes, no live edits, shared changes only by automatic shared-db promotion. Keep evidence private, preserve corrections and permissions, bound holds at 30 minutes. No unrelated handoff retirement.

## 8. Access

GitHub CLI read verified. Production access untested. See [credentials](https://github.com/u2giants/theoracle/blob/main/docs/agents/12-credentials-and-environment.md) and §12 for vibe_coding, local test isolation and deployment targets.

## 9. Risks

Unrecoverable history and unavailable receipt records must remain explicit. Do not treat shipments as receipts. Rebuild only from authorized evidence and rehearse rollback. The implementation lead retains live proof on #768.
