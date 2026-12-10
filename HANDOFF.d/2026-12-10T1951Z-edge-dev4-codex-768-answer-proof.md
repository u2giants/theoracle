---
summary: "Oracle #768 answer verification repair is merged. Source cleanup and report rebuild are proven. Production release and independent grading are still open."
kind: handoff
status: BLOCKED
read-when: Continuing Oracle #768 Phase 5 answer quality proof
issue: 768
owner: Codex chat 01a26129 on edge-dev4
---

# Oracle answer proof and release blocker

## 0. Business decisions

Albert approved removing the four fictional sources. All four were removed and
verified absent. No owner decision is pending. [Removal receipt](https://github.com/u2giants/theoracle/issues/768#issuecomment-7595962182).

## 1. What Oracle does

Oracle answers employees' questions using the company's documents, messages,
meetings and operational records. The Python brain builds reports and answers
questions. Coolify serves its published image on the [Oracle brain](https://oracle-brain.designflow.app).
The [repository guide](https://github.com/u2giants/theoracle/blob/main/AGENTS.md)
routes work and describes operating rules.

## 2. Goal and acceptance

Finish the [round-two handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1746Z-edge-dev4-claude-768-answer-quality-round2.md).
The earlier Codex run passed 0 of 8 with 53.4% mean independently verified
support. The acceptance bar is at least 7 of 8 and 0.90 mean support, using the
unchanged rubric with two runs of each question. Stop after two new failed
rounds. [Round-two counts](https://github.com/u2giants/theoracle/issues/768#issuecomment-7595065420).

## 3. Current state

- [PR #1253](https://github.com/u2giants/theoracle/pull/1253) merged as
  [dfe4b79e](https://github.com/u2giants/theoracle/commit/dfe4b79ef819e289d76cbc3ff4af6529903f134c).
  All 1,511 tests passed locally on a fresh database and the pull request's
  [Brain CI](https://github.com/u2giants/theoracle/actions/runs/48615871347)
  passed. The exact image published. No production release with #1253 was
  verified by 2:50 PM EST on 2026-12-10.
- Report repair [#1242](https://github.com/u2giants/theoracle/pull/1242) is
  live. A post-removal build completed at 2:36 PM EST and showed 13 department
  reports, 1 company report and zero fixture references at version 103. All
  14 were marked incomplete. The graph advanced to version 104 afterwards
  and another report build was queued. Answers load the newest published
  reports per department and company. The existing report creation timestamps
  are preserved on rebuild, so use the job completion and version to prove
  the refresh.
- [Counts and open proof](https://github.com/u2giants/theoracle/issues/768#issuecomment-7598477040). The last confirmed live image
  before the unsuccessful releases was [b20b6ec3](https://github.com/u2giants/theoracle/commit/b20b6ec3).
  No new Codex or Muse Ember grade exists. The original handoff remains open.

## 4. Failed release attempts

The release owner twice restored normal processing when active jobs remained
after a bounded drain. Another release on a descendant image independently
confirmed six active jobs. The largest classification job had stored results
for 48 of 6,909 passages and had added 24 in 15 minutes. The production code
was neither pinned nor restarted. Repeating the same short drain while those
jobs remain active will not resolve the dependency.
[Most recent release attempt](https://github.com/u2giants/theoracle/issues/768#issuecomment-7598439026).

## 5. Technical changes and evidence

[Answer verification](https://github.com/u2giants/theoracle/blob/dfe4b79e/apps/brain/brain/answer/answer.py)
requires a six-unit minimum for chunk citations, checks each claim and
attempts one rewrite before withholding it, and pairs each company-wide
citation with an exact finding and a source. Three citations are allowed per
sentence. The local and company-wide prompts request a next contact when
Oracle abstains. The internal support percentage can rise when claims are
withheld, so independent evidence and coverage remain essential.

## 6. Sequence for the successor

1. Read the latest [#768 release comments](https://github.com/u2giants/theoracle/issues/768)
   and check the running image and worker state. Use the [release procedure](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md)
   and its requirement for zero live jobs. If a release including #1253 has
   already landed, verify its ancestry and exact live image. Otherwise claim
   the slot only when the long-running work can clear in the normal drain.
   Proof is the exact healthy image and confirmation that workers resumed.
2. Verify the latest published reports have no fixture references and confirm
   the job and graph version. Reserve the release window for the evaluation,
   make one test request, and confirm the answer succeeds on the new image.
3. Run the matched live sets twice and grade with Codex and Muse Ember 1.1
   using the [original evaluation instructions](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1746Z-edge-dev4-claude-768-answer-quality-round2.md).
   Private preparation on the existing evidence host includes a runner that
   checks the exact image, protected loss analysis, a grader brief producer
   and optional original-source excerpts. File basenames are in the private
   workspace. Verify the global-question spread, the next contact on
   abstention, expected-point coverage, and the 7-of-8 and 0.90 gates.
4. Post only signed counts on [#768](https://github.com/u2giants/theoracle/issues/768).
   After a pass, update Phase 5 STATUS and drift, preserve any outstanding
   obligations and retire both handoffs under the successor rule. After two
   failed new rounds, post both sets of counts and leave live proof open.

## 7. Constraints

Never publish question text, answer text or company email. A restart invalidates
a live run. Do not deploy over active jobs or interfere with another owner
holding the slot. Use immutable images, repository gates and protected
credential transport. The read-only production checks use one connection and
bounded queries. Keep the rubric and prescribed models unchanged.

## 8. Access

GitHub, the live brain and the private evidence host were reachable. For
existing private evidence and access details, see the
[predecessor's evidence and access sections](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1746Z-edge-dev4-claude-768-answer-quality-round2.md).
Credentials remain in the `vibe_coding` 1Password vault.

## 9. Remaining risks

As of 2:50 PM EST, active work blocked release. The rebuilt reports had partial
coverage and can omit evidence. The superseded expected flowchart and disputed
expected point remain evaluation follow-ups. The deployed version, independent
results and decision to retire the handoffs remain open.
