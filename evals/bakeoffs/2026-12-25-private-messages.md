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
2. **Use the flat seat with its backup.** GLM-5.3 Flash did as well as Muse Ember, so a refused call goes to it. The rule for calls (`meeting_private.md`) differs and still has no backup.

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

## Method and limits

- **Truth:** read by hand. The 63 passages were found by a word search and by an earlier version of the judge, so talk that neither finds is not measured.
- **Questions:** 40 lines each, with 6 lines of context on both sides. Production uses the same size.
- **Routes:** OpenRouter, only hosts that keep no data. Production calls Meta directly first.
- **Teams chats and ClickUp** were not tested again with this wording. The change to the rule touches pay only.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-25-private-messages.zip`: 11 files, SHA-256 starts `bee5d78f4a36b6c5`.
