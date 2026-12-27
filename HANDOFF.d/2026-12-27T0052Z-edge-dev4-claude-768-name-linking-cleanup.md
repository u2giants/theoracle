---
issue: 768
status: OPEN
owner: claude/short-number-cleanup
---

# HANDOFF — name linking: clean-up of old short numbers, two checks, step loops (2026-12-27T0052Z, edge-dev4/claude)

## 0. ⚠️ BUSINESS DECISIONS ONLY THE OWNER CAN MAKE

None. The clean-up in step 3 is decided by the release owner (the AI session that runs Oracle releases), not by Albert.

Already settled, do not ask again:
- 2026-12-26, release owner: number-like measurements are not filtered out, and names joined by punctuation are not repaired. Counts are on [#768](https://github.com/u2giants/theoracle/issues/768#issuecomment-8086969888).
- 2026-12-26, release owner: the short-number rule goes into the next release. The clean-up does not.
- 2026-12-22, Albert: Oracle is not a production system; a release never waits for running jobs.

## 1. What this application is

Oracle is POP Creations' company brain. It reads documents, email, Teams and ClickUp, and answers staff questions. Its Python part ("brain", [apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain)) keeps a map in Postgres (Supabase, schema `cmap`):
- `mention`: a name found in a text. `entity`: the one map entry several mentions belong to. `relation`: a fact between two mentions.
- "Linking" (job kind `resolve`, [resolve.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/resolve/resolve.py)) decides which entry a mention belongs to.
- A mention can "wait": it stays unlinked with `waits_since` set ([waiting.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/resolve/waiting.py)). Its text stays searchable.

The brain runs in a container on Coolify. GitHub Actions run the tests on pull requests.

## 2. What we set out to do this session, and why

Fix nine review findings about the worker and name matching (all closed), then lower the error rate of linking for #768. A name that is only a short number ("1513") had one map entry for a price, a store number and an order. Late on December 26 the release owner also asked for a limit on step loops and a check of a new lookup.

## 3. Current state — what is true right now

| Work | State |
|---|---|
| Short-number rule, [PR #2794](https://github.com/u2giants/theoracle/pull/2794) | Merged ([1ad1b51a](https://github.com/u2giants/theoracle/commit/1ad1b51a)), all tests green. NOT live: it goes with the next release. |
| Clean-up of old entries, [PR #2795](https://github.com/u2giants/theoracle/pull/2795), branch `claude/short-number-cleanup` | Open on purpose, all tests green, never run on the live map. |
| Limit on step loops, [PR #2855](https://github.com/u2giants/theoracle/pull/2855) | Merged ([3e71a8fa](https://github.com/u2giants/theoracle/commit/3e71a8fa)), all tests green. NOT live: it goes with the next release. A loop of more than 3 steps writes no finding and no question; the job stats count it as `long_cycles`. |
| Repair of wrong order links, [#2857](https://github.com/u2giants/theoracle/issues/2857) | Not started. |
| Earlier linking changes [#2772](https://github.com/u2giants/theoracle/pull/2772) and [#2787](https://github.com/u2giants/theoracle/pull/2787) | Live since 7:05 PM EST December 26 (release 4fab5e7c). Effect not measured: linking was paused by the daily AI money stop until midnight EST. |
| Check of the new shortlist lookup (#2665) | Small part done, see section 5. |

**The rule:** an Artifact or Product name of up to four digits and no letters waits, unless (a) it comes from an order or item column of a table, or (b) a fact about that very mention calls it a PO, purchase order, sales order or container size, or (c) a person decided about that name. A later fact releases it (`release_told_numbers`).

**The clean-up:** [number_cleanup.py on the branch](https://github.com/u2giants/theoracle/blob/claude/short-number-cleanup/apps/brain/brain/resolve/number_cleanup.py) applies the same rule to what was linked earlier. It is a `resolve` job:
- `{"mode": "count_repairs", "step": "numbers"}` only counts. The result holds the numbers and 20 of the facts that would go.
- With `"apply": true` it saves every mention in `cmap.entity_repair` and unlinks it.
- `{"mode": "count_repairs", "step": "undo", "of": "<job id>"}` puts it back, within 14 days.

## 4. Everything we tried that did NOT work

- **A word beside the number in the mention's own quote** as the exception (the release owner's first idea): keeps 0 of 368 useful mentions and 0 of 45 facts. When a word stands there, the name was stored with it ("PO 1513") and links anyway. The words of the fact are used instead.
- **"invoice", "item", "style", bare "order" as words:** an invoice and a sales order of one customer shared a number in one entry; "item" was a place in a list every time; "style" stood before retailer category codes. All left out.
- **Judging a number before its facts exist:** the first version kept a new number waiting for ever, because names are read before facts and a number without an entry is not found by name. Hence `release_told_numbers`.
- **Comparing old and new shortlist for several product names in one query:** hits a 40–55 s limit. Use one name per query.
- **Joined count queries over the whole map:** time out. Use page samples and materialized steps.

## 5. Root causes and key findings

- Of 50 short-number entries read by hand, 35 mixed meanings and in 14 unrelated facts met. With the rule, 73 of 368 useful mentions and 37 of 45 useful facts stay, no wrong one gets in. Most of the lost mentions (237) are one container size. Measured before "PO 1513-2" was excluded; that touches about 1 in 210 such facts, and the 50 were not counted again.
- **Known limit:** a PO and a sales order with the same digits, or the same PO number at two customers, still join. Neither was seen. The review finding on it is in [#2805](https://github.com/u2giants/theoracle/issues/2805); its other points are fixed.
- **Shortlist lookup:** 12 customer and 10 department names against an exact search: first match and top 5 the same every time, top 25 the same in 21 of 22 (the other 23 of 25). Two product names, old against new: the new lists are better, the old lookup missed close entries. Two names are only an indication. One cold product lookup took 7 and 23 s new, 28 s old.
- The next release drops the old index (`entity_embedding_ivfflat_idx`), so old against new cannot be repeated for large kinds. Its statement, if it must come back: `CREATE INDEX CONCURRENTLY entity_embedding_ivfflat_idx ON cmap.entity USING ivfflat (embedding vector_cosine_ops) WITH (lists='100')`.
- **Step loops:** 17 of 20 longer loops read by hand rest on wrong links: a department, role or system used as a step (11), or different work under one name (6). Table in [#2857](https://github.com/u2giants/theoracle/issues/2857).

## 6. Exact next steps

1. **After the next release:** read the stats of the first `contradictions` job. Expect `long_cycles` near 1,550 and no jump in new open findings. Done when both hold; else tell the release owner at once.
2. **Shortlist check, after midnight EST once linking runs.** For about 20 names each of Product, Artifact, Step and Metric, one name per query: take the new lookup's list (200 candidates by binary distance, reranked by `cmap.entity_vector`, best 25; the SQL is `_shortlist` in resolve.py) and the best 25 of the same search with 1,000 candidates (`hnsw.ef_search = 1000`). Count how many of the best 1, 5 and 25 agree. Also compare `skipped_slow` in the stats of `resolve` jobs before and after the release. Done when the numbers are with the release owner. If the first match differs for more than 1 in 20 names, say so before anything else.
3. **Clean-up.** When #2794 is live and its first full linking run is over: ask the release owner to merge #2795 and to queue the counting step; their approval is needed for each job. Show them the 20 facts in the result. Only on their yes, queue it with `"apply": true`. Done when a second counting run reports 0 mentions, or the release owner declines and #2795 is closed.
4. **Measure the rule.** After the first linking run with #2794: `numbers_aside` in the job's stats, and 20 waiting short numbers read by hand. Done when counts, without real codes, are on #768.
5. **#2857.** Leave a link out of the loop search when one end is a Role, Department, System, Person, Customer or Licensor; read 20 of the short loops before and after. Done when the counts are on the issue.

## 7. Constraints and gotchas in force

- No deploy, drain, restart, queued job or live database write without the release owner.
- Live reads: one light query at a time, each as `begin transaction read only; set local statement_timeout='…'; …; commit;`, through the Supabase connector. Never port 5432, and never a session-wide read-only setting on port 6543.
- The repository is public: no staff names, message text or real order codes in issues, pull requests or commits.
- Merge by pull request, only when every test is green. No model tests on Oracle's OpenRouter key without asking the release owner. The $36 daily stop stays.
- A plan by another session pauses `resolve` at $20 a day. The counting and clean-up steps are `resolve` jobs too and would wait until midnight EST.
- "Brain tests" need a database, so they run only in GitHub Actions. Locally, from apps/brain: `uvx ruff check brain tests`, `uvx ruff check brain --select C901 --config "lint.mccabe.max-complexity=25"`, `uv run mypy`.
- Changing linking so that a mention stays unlinked: set `waits_since`, or it blocks the batch for ever.

## 8. Access and environment

- GitHub through `gh` as `u2giants`; sign posts with `$AI_GH_SIGNATURE`.
- Live map: Supabase connector `supabase-oracle`, read only.
- Secrets: 1Password vault `vibe_coding`. None were needed or seen in this work.

## 9. Open questions and risks

- How many mentions the rule sets aside on the full map is not known: only samples were counted.
- `release_told_numbers` runs at the start of every linking run. Its plan uses the waiting-name index, but it was not timed on the live map.
- The clean-up leaves emptied entries in place, without mentions. That is intended: undo needs them.
- The 147 step loops of up to 3 steps, which do write findings and questions, may have the same wrong links. Nobody has read them.
