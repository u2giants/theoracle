---
summary: "Remaining private Oracle decision-model accuracy checks and the preserved public benchmark."
kind: handoff
status: BLOCKED
read-when: "Resuming the Oracle decision-model comparison on private message or interview examples."
issue: 768
owner: codex/768-decision-model-benchmark
---

# Oracle decision-model comparison

## 0. Owner decisions

Albert said “so keep Liquid D1.3 Ultra for all” after reviewing the expanded public comparison. This chat confirmed that Liquid stays on passage classification, business-area assignment, and printed-date checks. The user also reported adding Gemini Decision 1 to the OpenRouter allowlist. Authority for that allowlist change came from Albert in his chat. No production model, database role, or retention rule was changed here.

## 1. Application

The Oracle builds and queries POP Creations' company map. It uses decision models for passage types, business areas, date screening, message triage, and Teams interview judgments.

## 2. Goal

Compare Gemini Decision 1, Liquid D1.3 Ultra, and SubQ Snap 1.3 on the same real input and score each job against fixed expected answers. Preserve Albert's model choice while finishing the jobs lacking private-data evidence.

## 3. Current state

The [comparison record](https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/subq-2026-12.md#decision-models-on-public-oracle-examples--2026-12-08) gives results from 145 cases. All three answered every case. The [existing Oracle program issue](https://github.com/u2giants/theoracle/issues/768) is open. This closeout stages only documentation and this handoff on its dedicated pull request. Check the pull request state and exact main commit before treating this record as landed.

## 4. Attempts that did not work

The first Gemini request hit a model allowlist rejection. After Albert added it, Gemini answered public text but the same endpoint returned 404 when asked for zero retention. The generic database gate refused the private-evidence class. The documented database-read gate passed, a metadata query confirmed a server-enforced read-only transaction, and the dedicated benchmark role was absent. Earlier reports preserved aggregate results and digests without a locally retrievable frozen private dataset.

## 5. Findings

Liquid led the public comparison overall and on the date screening. Snap led on the passage labels, and Liquid and Gemini tied for business-area assignment. The public data does not measure how any of the three handles private intake or Teams interview replies, stop and resume intent, or answers about employee responsibilities. Message sorting also has a separate production model selection, as documented in [the intake change](https://github.com/u2giants/theoracle/pull/897).

## 6. Exact next steps

1. Recheck an approved zero-retention Gemini route with a generic test prompt. Confirm the exact account, endpoint and privacy terms before any private examples are sent. If Gemini is still ineligible, leave the private three-way test open.
2. Locate the prior frozen and labeled cases in approved private custody using the prior [message qualification proof](https://github.com/u2giants/theoracle/blob/main/docs/verification/2026-11-21-pm-intake-step-2-3-qualification.md). If new examples are needed, obtain policy-permitted access to a dedicated SELECT-only benchmark reader through the owning workflow. Verify the reader, target, and transaction mode. A metadata read does not authorize extracting private content.
3. Freeze matching inputs and expected labels before calling providers. Score message sorting with its category and safety checks from [the app's intake logic](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/gate.py), and score interview reply, stop/resume and profile judgments using [interview intake](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/interview/inbound.py) and [profile logic](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/interview/profile.py). Add a private date sample only after the same access checks. Record per-job correct/total, important false negatives and call errors. Publish only totals and limitations.

## 7. Constraints

Use the same samples, labels and intended decisions for each model. Keep raw employee records and credentials out of public output. Use no production writes, no guardrail relaxation, and no changes to Oracle's selected models for this benchmark. Keep the live proof item on the existing issue.

## 8. Access and environment

Use the protected 1Password injection described in [Oracle credentials guidance](https://github.com/u2giants/theoracle/blob/main/docs/agents/12-credentials-and-environment.md). The [earlier SubQ rerun procedure](https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/subq-2026-12.md#rerun) describes the temporary reader design and provider access. The GitHub source of truth is [Oracle main](https://github.com/u2giants/theoracle/tree/main).

## 9. Open work

- [ ] live proof — Score the remaining jobs on identically labeled private Oracle cases once both provider privacy and benchmark access are verified. Attach aggregate evidence to [issue #768](https://github.com/u2giants/theoracle/issues/768).
