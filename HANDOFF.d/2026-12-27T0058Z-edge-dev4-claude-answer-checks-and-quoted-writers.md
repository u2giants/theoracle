---
summary: "Answer checking: live proof of the second look (2851), the wrong-speaker fix (2847), and smaller open points."
kind: handoff
status: OPEN
read-when: "Working on how an answer's sentences are checked, reworded or dropped, or on whose name a quote carries."
issue: 520
owner: claude/handoff-answer-checks
---

# Answer checks and quoted writers: what is left (#520, #2764)

Written December 26, 2026, 12:58 PM EST, on edge-dev4 by the chat "Answer and report fixes (11 issues)", closed because its coordinator closed the whole group. Finished only when every step in section 6 is proven.

## 0. Business decisions only the owner can make

None. **Already settled, do not re-ask:** no new AI model without the owner; users never see single emails, only answers; a release may take Oracle down at any time.

## 1. What this application is

Oracle answers staff questions of POP Creations, a licensed home-decor company, from its emails, Teams chats, ClickUp, meetings, order systems and written business rules. Public code: [u2giants/theoracle](https://github.com/u2giants/theoracle). The brain ([apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain), Python, Postgres schema `cmap`) drafts an answer, checks each sentence against its quote, rewords what fails and drops the rest. The website is [apps/web](https://github.com/u2giants/theoracle/tree/main/apps/web). A merge does not put the brain live; a release does, and only the release owner makes one.

## 2. What we set out to do, and why

Eleven review issues first (1063, 1069, 1121, 1208, 1653, 1675, 1731, 1890, 1894, 1976, 1990), then faults seen in live answers: a reworded sentence that loses its condition ("add 7 days"), right sentences dropped, and a quote under the wrong person's name.

## 3. Current state

- **Issues:** all closed except [#1990](https://github.com/u2giants/theoracle/issues/1990) (step 6) and [#2764](https://github.com/u2giants/theoracle/issues/2764).
- **Live since December 26, 7:05 PM EST (release 4fab5e7c):** [#2785](https://github.com/u2giants/theoracle/pull/2785), [#2789](https://github.com/u2giants/theoracle/pull/2789) (a rewrite that loses a limit is refused), [#2792](https://github.com/u2giants/theoracle/pull/2792).
- **Second look at the whole passage, [#2851](https://github.com/u2giants/theoracle/pull/2851):** not merged when this was written; open on branch `claude/lost-limit-second-look`, read and accepted by the release owner, last push only splits a function. The writing chat merges it once every test is green; look at the pull request for its state now. Code: `_passage_texts`, `_check_and_rewrite` and `_verify_support_inner` in [answer.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/answer/answer.py).
- **Wrong speaker, [#2847](https://github.com/u2giants/theoracle/pull/2847), branch `claude/quote-names-its-writer`:** not merged when this was written; its three test groups passed and only the closing test job was running. The writing chat merges it once that is green; look at the pull request for its state now. Code: `apps/brain/brain/read/writer.py`, used in `_finalize_citations` and in `get_source_chunks`.
- No migration, job or live data change is outstanding. No database claim is held.

## 4. What did not work

- One more line in the rewriter's instruction to keep names and conditions: no gain, 72 rewrites accepted either way.
- The whole passage as evidence of the *first* check: 22 of 128 judged calls wrongly accepted against 9 with the quote. Keep it for the second look only.
- Asking the rewriter again with the lost words was considered and not built: the short quote still would not support them.
- A second look only for refused rewrites did not repair sea-days. Its main sentence had no source number and took the other path ("beside a source"), which now gets the look too.
- Test questions asked by a script fall under the daily limit on Muse. Once it is reached the backup, GLM-5.3 Flash, does the checks, and more slowly. Such a test does not show live quality.
- Local runs cannot do the database tests ("fixture 'db' not found"); only the pull request can.

## 5. Findings

- Quotes are often fragments (one table row), so "partly supported" often means "quote too short".
- Results change between passes on the same draft. Use at least two passes.
- `tests/test_private_papers.py` lists every serving function that reads passages without the shared visibility rule. Use the rule, or add the function there with a reason.
- A test on the database's plan for `mention` can fail by chance on an almost empty table; #2847 makes it steady.
- The full numbers: [record of the second look](https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/2026-12-26-second-look-at-the-passage.md), [record of the refused rewrites](https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/2026-12-26-rewrite-keeps-limits.md).

## 6. Next steps, in order

1. **#2851 and #2847:** merge each only when every test is green (the AI review and "fix / prepare" are not tests), then tell the release owner. *Done when* both show MERGED.
2. **Live proof of #2851 after the release that holds it.** The release owner asks sea-days three times and invoice, customers and licensor once, on live. *Done when* sea-days gives "about 35 days" each time and "add 7 days" never stands without the warehouse. If sea-days fails there, that is a new finding: read which sentence was lost and on which path, then act.
3. **Licensor question:** "Which licensor takes the longest to approve, and at which stage do we lose the most time?" In the test the writer gave up with a draft of 226 characters, so no check ran, although an earlier draft had cited a list of response times per licensor. Find whether that list was among the retrieved passages. *Done when* the cause is named with evidence, or the answer gives the list.
4. **Count on the first 20 new live answers:** the log lines `rewrites: made= lost_a_limit= right_by_passage= reworded_from_passage=` and `sentence checks: kept= lost= uncited=`. Split by hand into "wording only" and "not supported before"; the line does not split it. The release owner saves the log at the next release. *Done when* the counts stand on #520, without text.
5. **Show the reader the longer quote** when a kept sentence rests on the whole passage. The release owner wants this later, not now; it also answers the review's objection ([#2854](https://github.com/u2giants/theoracle/issues/2854)), whose note about calls missing from the usage totals is open too. *Done when* the source shown under such a sentence contains what it says.
6. **#1990, draft [#2042](https://github.com/u2giants/theoracle/pull/2042):** blocked until the release owner confirms search under load and that `passage_index` job 520fc296-ab86-47db-9ab5-38b11265a895 has run. Then merge it. *Done when* #1990 is closed.
7. **#2764, second step:** decisions take their time, and department hints their person, from a passage's first message. Not started. *Done when* the "Done when" list of #2764 holds. [#2850](https://github.com/u2giants/theoracle/issues/2850) holds the review of #2847; both blocking points are fixed in it, the note on headings such as "Shipping:" is left as it is (no name is safer than a wrong one).
8. **16 old answer sentences were never checked** (turns starting d43603a8, 3b127e60, e7f3b522, 3d9e7a6d, 2019eda3, 7a38f323, 0dcff081). Recheck them only with a paid-test slot from the release owner, and make each write recoverable. *Done when* each has a verdict.
9. **Live proof of two older fixes**, by the release owner: dates on map lines ([#2604](https://github.com/u2giants/theoracle/pull/2604)) and the "slowest month" number. *Done when* one live answer shows each.
10. Later, small: keep a point's number and title when only its first sentence is dropped. *Done when* a test covers it.

## 7. Constraints

- Only the release owner drains, deploys or queues brain jobs, and runs paid tests. Prepare the script and rehearse it without spending.
- Live database: small, indexed, read-only queries under 25 seconds, never through the session pooler (port 5432).
- The repository is public: numbers only, no message text, staff names or private paper ids.
- Two open pull requests at once was the agreed limit; never merge on red.
- Do not loosen the comparison in `_loses_a_limit` without new numbers.

## 8. Access and environment

GitHub as `u2giants`. Database reads through the Supabase connection of the Claude app. Secrets are in the 1Password vault `vibe_coding`; none is needed for steps 1 to 5. Test scripts, inputs and outputs: `Dropbox/ai/bake-offs/theoracle/2026-12-26-second-look-at-the-passage.zip` (the scripts `second-look.py` and `look-again.py` explain their own use).

## 9. Risks

- The second look can keep a wrong sentence that the check accepts from a long passage. None was seen in 167 kept ones, read by one reader, nor among 14 wrong ones, but part of that ran on the backup model.
- It adds up to three calls, one after the other, for a refused rewrite; mostly 0 to 4 seconds were measured.
- December 26: the release owner and this chat agreed to merge #2851 on green tests, sea-days answered and 0 of 14 wrong sentences kept as written. Sea-days passed 2 of 3 times on the backup model, and the release owner said to merge.
