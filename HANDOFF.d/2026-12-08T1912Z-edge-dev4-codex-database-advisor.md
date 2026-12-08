---
summary: "Continue the four Oracle database improvements from the linked plan."
kind: handoff
status: OPEN
read-when: starting the database advisor implementation
issue: 1072
owner: codex/oracle-advisor-plan
---

# Oracle database advisor continuation

0. **Owner decisions.** None. Benchmark and ownership decisions belong to the implementing lead.
1. **Application.** Oracle answers employee questions with evidence from company sources.
2. **Goal.** Improve search and ingestion while preserving citations, access and database checks.
3. **State.** Planning delivery only. [Parent and four children](https://github.com/u2giants/theoracle/issues/1072) track implementation. This handoff and the [implementation plan](../plan_oracle_database_advisor.md) are delivered together. No runtime changes deployed by this planning session.
4. **Dead ends.** The default database connector points elsewhere. The historic slow statement is different from the current code. See plan §§5–7 before choosing a fix.
5. **Findings.** See §6 for statement timings, cleanup lookup, existing embedding transaction and trigger privileges.
6. **Next.** Follow phase 1, then 2, 3 and 4; each gate is specified in §9. Begin by matching serving revision to the search statement. Prove the outcomes on each existing child.
7. **Constraints.** Isolated checkout, owning migration path, qualified trigger dependencies and unchanged access. Re-read [release rules](https://github.com/u2giants/theoracle/blob/main/docs/agents/13-deployment.md).
8. **Access.** Use the current Oracle production entry in the protected vault; §12 describes identity checks and disposable test setup.
9. **Risks.** Separate maintenance queries from employee requests; identify the official source of each trigger before proposing its migration. Search scope and retry integrity are acceptance gates. Retire this handoff only under the repository successor rule.
