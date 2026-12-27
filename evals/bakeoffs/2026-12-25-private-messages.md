---
summary: "The rule that finds private talk in email and chats without mistaking a repaid work cost for pay, on Muse Ember 1.1 and GLM-5.3 Flash."
kind: decision
status: current
read-when: changing the private-talk rule for messages, its model or its backup
---

# Private talk in email and chats (2026-12-25)

Tracking issue: [#520](https://github.com/u2giants/theoracle/issues/520). Owner ruling Q126: private talk is cut out and the business around it stays.

## Decision

1. **Ship the rule in `brain/prompts/private_messages.md`.** Paying a person back for work costs is not pay.
2. **Use the private-talk seat with Muse Ember 1.1 only, no backup.** GLM-5.3 Flash did as well on email, but on Teams chats it cut business wrongly in 5 of about 140, over the limit of 1 in 50. A refused call waits. The rule for calls (`meeting_private.md`) differs.

## Results

Each set was judged twice. "Marked" means at least one line was marked.

| Set | Muse Ember 1.1 | GLM-5.3 Flash |
|---|---:|---:|
| 18 private email conversations, marked | 18 and 18 | 18 and 18 |
| 4 business conversations with a private-sounding subject, marked | 0 and 0 | 0 and 0 |
| 95 random email conversations (73,262 words), marked | 2 and 1 | 1 and 2 |
| Words cut from those 95 | 21 and 1 | 1 and 33 |
| 63 private email passages, marked | 63 and 61 | 63 and 60 |
| Cost of 1,324 passages | $0.23 and $0.20 | $0.13 and $0.12 |

In the random set, Muse Ember marked a login code (right, both times) and one remark to a supplier (wrong, once).

**The shipped code on whole conversations, subject included (one run each):**

| Set | Muse Ember 1.1 | GLM-5.3 Flash |
|---|---:|---:|
| 18 private conversations, cut | 18 | 18 |
| 99 business conversations, cut | 3 | 4 |
| of those, wrong after reading each | 1 | 2 |

The right cuts were a login code, an account activation link and a person's own phone number. One wrong cut took a subject line that names salaries; the message itself stayed.

**Teams chats and ClickUp, the shipped rule on stored passages (one run each):**

| Set | Muse Ember 1.1 | GLM-5.3 Flash |
|---|---:|---:|
| 150 Teams passages, cut | 10 | 13 |
| of those, wrong after reading each | 2 | 5 |
| 150 ClickUp passages, cut | 0 | 0 |

Muse Ember left one chat about family holidays that GLM cut. The number of private Teams chats is not known, so the share it finds is not measured. The ClickUp set had no private talk, so it shows only that business stays.

**Commission, outside job changes and company taxes (Muse Ember 1.1 only, one run each):** two live counts read by hand showed that a sales rep's commission stayed, and that a customer's staff change and a company tax return were cut. The rule now names all three.

| Set | Rule before | Rule now |
|---|---:|---:|
| 53 pay conversations, marked | 48 | 50 |
| 18 private emails, cut | 18 | 18 |
| 4 emails chosen as business, cut | not rerun | 0 |
| 95 random emails, cut | not rerun | 3 |

The 3 pay conversations still missed state a commission to a rep's company. Earlier wordings of the same change marked 51 to 53 of the 53. One customer team's staff change is still cut. The 3 random emails lost 38 of 76,362 words; they were not read again.

**Asking twice (Muse Ember 1.1, the new rule, six runs):** one answer against cutting what either of two answers marks. Two answers are the 15 pairs of the six runs.

| Set | One answer | Either of two |
|---|---:|---:|
| 53 pay conversations, marked | 51 to 53, average 51.8 | 52 to 53, average 52.6 |
| 18 private emails, cut | 18 | 18 |
| 95 random emails, words cut of 76,362 | 15 | 27 |
| 150 Teams passages, words cut of 15,040 | 285 | 372 |

Asking twice narrows the gap and does not close it: two conversations were marked in only 3 of 6 runs. It doubles the price. Not adopted; measured only. In the one-run test above, 34 of the 38 words lost in random emails were business: a request for system access for a new designer.

**Freelancers, design remarks and leave (Muse Ember 1.1 only, December 26):** the wording was changed in steps on named cases, so those counts are not an independent measure. The last wording was run once or twice on each case.

| Set | Last wording |
|---|---|
| Payment notices with a freelancer | the freelancer's amounts cut in every run |
| Remarks on a design (3) | stay; one line of plain praise is cut |
| Factory and supplier conversations (14) | no price cut; one absence notice cut |
| Work costs paid back (3) | stay, except one of them in 1 of 2 runs |
| Asked-for leave and absence notices | cut in both runs |

288 conversations that no wording was tuned on were asked once with the wording before the last. 49 were marked. Reading the marks found no conversation that lost an order, a price of a company or a process. A word search of the lines that stayed found four misses: two leave requests and two looks at a job or freelance candidate. The last wording catches those four; it was not run on the other 284.

**The question about the whole conversation (282 labelled conversations, one run):** 51 of 53 wholly private ones left out. The two others lose lines only. Of 205 labelled "lines", 9 were left out whole. On reading them, seven are about one person's hiring, pay or a quarrel, and two hold a little work. The 7 of 205 were judged after the answer was known.

## Method and limits

- **Truth:** read by hand. The 63 passages were found by a word search and by an earlier version of the judge, so talk that neither finds is not measured.
- **Questions:** 40 lines each, with 6 lines of context on both sides. Production uses the same size.
- **Routes:** OpenRouter, only hosts that keep no data. Production calls Meta directly first.
- **Teams chats and ClickUp** were judged as single passages, not as whole conversations.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-25-private-messages.zip`: 11 files, SHA-256 starts `bee5d78f4a36b6c5`.

`Dropbox/ai/bake-offs/theoracle/2026-12-25-private-messages-teams.zip`: 3 files, SHA-256 starts `8ff613ab67717fbd`.

`Dropbox/ai/bake-offs/theoracle/2026-12-25-private-messages-twice.zip`: 10 files, SHA-256 starts `c6d53b48d4f91e75`.

`Dropbox/ai/bake-offs/theoracle/2026-12-26-private-messages-whole.zip`: 32 files, SHA-256 starts `94753148846033f9`.

## Praise that opens a design remark (2026-12-27, Muse Ember 1.1 through OpenRouter)

A real task comment thanked two designers by name and then suggested a change. The rule
cut it as remarks on a coworker, so reports resting on the older version were asked about
a plain design question. One clause was added under `performance`.

| Lines | Rule before | Rule now |
|---|---:|---:|
| The real comment, runs that cut it | 3 of 4 | 0 of 4 |
| 4 invented remarks on a coworker, cut in both of 2 runs | 4 | 4 |
| 3 invented remarks on a piece of work, cut at least once | 1 | 0 |

Time off: by keyword, then this rule on a sample, about 1,000 stored email threads, 50
Teams chats and 1 ClickUp task hold a `leave` line that was never cut and will be cut
when each is next stored.
