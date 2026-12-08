---
summary: "Start the ClickUp content and history recovery plan for issue 768."
kind: handoff
status: open
read-when: taking ownership of ClickUp Docs, attachments, task fields and history recovery
issue: 768
owner: codex/clickup-content-plan
---

# ClickUp content recovery

## 0. Owner decisions
None required to start. Keep ambiguous business meaning unknown and proceed with supported records.

## 1. Application
Oracle is POP Creations' employee question-answering system. It uses a Vercel web app, Coolify brain and Supabase. Read the [implementation plan](../plan_clickup_content_recovery.md) first.

## 2. Assignment
Deliver an executable plan for missing ClickUp content, recoverable history, and employee answers verified from originals. Implementation belongs to the next lead.

## 3. Current state
Planning baseline dbe19511556b. Task/comment intake exists. A private read-only sample confirmed readable pages and attachment listings. File decoding and live answer acceptance remain open. No runtime change in this session. See plan §§3–6 for counts and evidence.

## 4. Dead ends
Task list responses do not include Doc content. A task timestamp does not prove its children were processed. Prior retries left 867 incomplete histories; repeating the original census blindly adds no evidence.

## 5. Findings
[Task renderer](https://github.com/u2giants/theoracle/blob/dbe19511556b/apps/brain/brain/intake/clickup.py#L62) omits business fields from rendered text. [Workspace collector](https://github.com/u2giants/theoracle/blob/dbe19511556b/apps/brain/brain/intake/clickup.py#L273) skips unchanged tasks. [History reconciliation](https://github.com/u2giants/theoracle/issues/768#issuecomment-7420369381) distinguishes missing evidence from missed import.

## 6. Next steps
1. Freeze the private inventory and employee answer key; verify a baseline for each question.
2. Implement the access contract and three intake paths per plan steps 2–7; verify each source anchor and negative access case.
3. Recover event evidence per step 8; reconcile every residual cohort.
4. Run steps 9–11 through normal intake and Ask; publish counts and citation pass rates on #768.

## 7. Constraints
Use scoped worktrees and protected release paths. No ClickUp writes. Keep data and employee identities private. Do not count an unverified boundary as complete.

## 8. Access
Use the ClickUp read credential in the vibe_coding vault and the existing authorized Oracle identities. See plan §12 for the exact item and local entry point.

## 9. Risks
As of Dec 8 visibility varies per item; observed formats may require conversion and some original history may never be provable. The plan assigns each exception a reason and preserves partial evidence. The planning self-audit covered §§0–9, the reciprocal link, known failed approaches, named checks and access.
