---
summary: "D1.3 Ultra now asks whether a conversation is about the work (drop below 0.1): it lost 2 of 166 business conversations where GPT-6 Luna lost 23. Luna still sorts what passes."
kind: decision
status: current
read-when: changing the filter that keeps or drops conversations, its model or its question; adding a question to the passage-kind request
---

# A decision model on "is this about the work?" (2026-12-30)

Albert asked for a yes/no question by a decision model: "does this have to do with the operations of a wholesale importing
company: sales, production, sourcing, logistics, design, licensing?" Today GPT-6 Luna sorts each conversation into one of
four groups, and two of the groups are dropped.

## Decision

**Switch, with the cutoff at 0.1.** First decision, the same day: no switch, because the pass mark fixed before the run was not
met. At no cutoff did D1.3 Ultra both lose at most 2 business conversations and drop at least 80% of the rest. **The
coordinating session changed it** on December 30, for these reasons: Albert's order is that a decision model does this filtering, lost business
talk cannot be seen later, and extra chatter only costs a little reading.

**The cutoff was picked after seeing these results**, so they do not prove it. Check: after the switch, 50 fresh dropped
conversations are read by hand. If more than 2 are business, the switch is undone.

**D1.3 Ultra only drops. Luna still sorts** what passes into company knowledge and routine, and no longer drops any of it. Both judges
found company knowledge in 51 of the 300; Luna found 41 of them, D1.3 Ultra 9.

**Extra reading:** about 54 more conversations a day. They come in as routine, which is stored for search and not read
for the map, so the cost is a few cents a day, well under the $1 limit set for the 0.1 cutoff.

## Sample and truth

- 300 stored conversations judged by Luna since December 10: 150 dropped, 150 kept; mail, Teams and ClickUp. Left out: closed,
  hidden, withdrawn and deleted ones, and any with a password or key. Dropped ones are over-represented on purpose.
- Two blind judges agreed on 278. The session read the other 22 by hand without seeing D1.3 Ultra's answers and
  called 13 of them business, on the cautious side. Truth: 166 business, 134 not.
- `qwen/qwen3.7-plus` was the planned first judge. It has no host that keeps nothing, so `qwen/qwen3.8-27b` took its place
  before any judging.

## Results

| Arm | Business lost, of 166 | Company knowledge lost, of 41 | Not business, dropped, of 134 |
| --- | --- | --- | --- |
| GPT-6 Luna, stored answers | 23 | 0 | 127 (95%) |
| D1.3 Ultra, today's four groups | 14 | 0 | 81 (60%) |
| D1.3 Ultra yes/no, drop below 0.05 | 0 | 0 | 65 (49%) |
| below 0.1 | 2 | 0 | 85 (63%) |
| below 0.2 | 5 | 0 | 103 (77%) |
| below 0.3 | 6 | 0 | 113 (84%) |

- Both passes gave the same numbers. No errors in 1,200 calls. Speed: p50 0.14 s, p95 0.22 s. Cost: $0.034 per 1,000.
- **Without the 22 read by hand** the 0.3 cutoff loses 2 of 153 and drops 87%, which would pass. So the result rests on
  borderline cases: a bare item number, a server alert, a note on attendance, a request to merge code.
- Of Luna's 23, both judges called 15 business. Most are a bare file name or a short notice: a customer's weekly order
  file, quality samples for a customer, a mention in a sample request.
- **Weighted to all 54,136 conversations of the period:** Luna keeps 78% and loses about 1,600 business conversations (4% of
  them). The yes/no question keeps 90%, 85%, 82% and 80% at 0.05, 0.1, 0.2 and 0.3, and loses about 0, 480, 720 and 770.
  These rest on a few cases each, so they are rough.

## Two questions in one request: do not

For the business area (#3115), 382 stored passages were asked the passage kind and the area, each alone and both in one
request, two passes. **Together, the kind changed for 49 passages and the set of areas for 175;** 5 of 15 passages skipped as
chatter would have been read. Alone, both passes were the same. So each question keeps its own request.

## Routes and cost

`liquid/d1.3-ultra` through OpenRouter decisions; judges `qwen/qwen3.8-27b` and `deepseek/deepseek-v4.1-flash-1214`, low effort. All on
hosts that keep nothing, with the tests-only key. Total: $0.33.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-30-decision-model-about-the-work.zip`: 12 files, SHA-256 starts `f6d543ba9d2501d9`. It holds company text and
stays out of this repository.
