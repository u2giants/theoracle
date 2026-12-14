# Handoff: independent source auditor for the Oracle evidence refactor (#768)

## 1. Goal
Finish the independent auditor's share of A2 in [the plan](https://github.com/u2giants/theoracle/blob/main/plan_oracle_evidence_refactor.md): sealed question inventory, draws, delivery cohorts and reference priorities, later E1 custody. Tracked on [#768](https://github.com/u2giants/theoracle/issues/768).

## 2. Who may pick this up
Only a session that never designed, implemented or tuned B4 or C1 and will not. It must not read Oracle's answers, derived tables or extraction output; original source records only. It must not give implementers expected answers, unseen histories or labels. An implementation session reading this file must stop at this section.

## 3. State on 2026-12-14
A2 is partial and stays open. Registration, group minimums, quotas, the draw algorithm, the history seed commitment and the counts are in [the registration](https://github.com/u2giants/theoracle/blob/main/evals/oracle-acceptance/README.md). The history review order is fixed; no history is selected, no label written, no pilot issued. The lead side (selection mode and gate) merged in [#1476](https://github.com/u2giants/theoracle/pull/1476).

## 4. Where the private material is
On the owner's Windows PC, in the auditor's private folder and its sealed Dropbox copy. The coordinator session knows the location. The record there (`AUDITOR_RECORD.md`) lists every seal and digest. Never print a seed file, never commit anything from it, and never reroll a seed.

## 5. Remaining work, in order
1. Delivery cohorts: adjudicate ranked histories from originals, using ColdLion invoice lines net of reversals as receipt evidence; fill 10 pilot (at least 8 delivered) and 40 fresh (at least 32), with the controls in the registration. Give the lead only the pilot and sanitized counts.
2. Questions: wait until the owner says mail, ClickUp and Teams chats are ingested and analyzed, rerun candidate collection ([job](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/eval/audit_questions.py)), and have the owner review the set. Only then seal the inventory, generate the seed once and [draw](https://github.com/u2giants/theoracle/blob/main/evals/oracle-acceptance/draw.py).
3. Write reference priorities for each selected exception, cross-department or advice case before seeing any answer.
4. At E1: keep the 40 unseen histories and labels sealed until unblinding.

## 6. What was tried and failed
- No proof-of-delivery or delivery-date field exists in the ERP mirror, or in ColdLion's Dec 10 description of its new inventory transaction feed; no reply to the owner's same-day follow-up was found.
- Earlier collection runs were partial (refused chats, unread mailboxes, QC grouped as Production; the grouping is fixed). Counts in the registration say which run they come from.
- Mandarin Sourcing had 9 families against a floor of 10; do not lower floors or translate to fill them.

## 7. Rules that still apply
Owner: users never see mailboxes or individual emails; no approver contact before the owner reviews the questions; Teams channels out of scope. Secrets only through 1Password references. Production read-only; releases only through the release owner.

## 8. Verify success
`evals/oracle-acceptance` tests pass; an independent replay reproduces each selection from the sealed inventory and revealed seed; the plan's A2 row moves to closed only when every element in the registration's last table is done.

## 9. Retention
Delete this file only when the auditor's A2 and E1 work is proven done.
