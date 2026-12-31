---
summary: "The question whether a whole conversation is private now names somebody's own insurance, home, car and purchases: the missed conversation is caught in 35 of 35 runs, against 7 of 15."
kind: decision
status: current
read-when: changing private_whole.md or trusting one answer of the whole-conversation question
---

# Is the whole conversation private? (2026-12-31)

After the cut of private lines, Muse Ember 1.1 is asked whether the rest of an email or Teams conversation may stay.
On one conversation about a person's own insurance it answered "lines" (stay), and that answer was kept. Tracking:
[#520](https://github.com/u2giants/theoracle/issues/520). The release owner asked for the test.

## Decision

**Ship the second new wording of `private_whole.md`.** Private: somebody's own or a household's insurance, home, car
or purchases. Business: the same things when the company pays for its business, and public holidays and closing days.
The question for single lines (`private_messages.md`) stays as it is.

## Sample and truth

- **79 real email and Teams conversations** that had lost private lines, with one of them wrongly kept.
- **8 made-up ones:** four about company insurance, a van, and purchases (stay), four about private ones (leave out).
- Truth: the session that wrote the wording read 14 of the 79 as business or private, and each one whose answer
  changed. The others were compared only with the answer already kept.

## Model

Muse Ember 1.1 (`meta/muse-ember-1.1`) on the tests-only OpenRouter key: host Google only, no retention, no other
host, low effort, 6,000 tokens at most. Live, Oracle calls it at Meta directly. All runs cost about $0.15.

## Result

Repeated runs, without the calls the host refused for being too many at once:

| Conversation | Old wording | First new wording | Second new wording (**chosen**) |
|---|---|---|---|
| The missed one: left out | 7 of 15 | 15 of 15 | 20 of 20 |
| A list of public holidays: stays | 15 of 20 | 14 of 25 | 20 of 20 |
| 12 other business ones: stay | not run | 60 of 60 | 59 of 60 |
| 4 made-up business ones: stay | 60 of 60 | 60 of 60 | 20 of 20 |
| Made-up private purchase: left out | 0 of 12 | 14 of 14 | 5 of 5 |
| Made-up kitchen at home: left out | 9 of 13 | 15 of 15 | 5 of 5 |
| Made-up home insurance and own car: left out | 42 of 42 | 33 of 33 | 10 of 10 |

One run of the chosen wording over all 87: the missed conversation is left out, the 8 made-up ones are right, and one
other real one changed, to "unsure". It is three short business lines with an item number marked by mistake.

## Limits

- **One answer is partly chance near the line.** Two real Teams chats waver with every wording, and the answer is
  kept. The release owner wants the majority of three answers before the first cut over the wider set.
- The second wording was written after its failure on the list of holidays was seen, so that row is no unseen proof.
- About 195 conversations had been kept by this question; the text of 79 was at hand.

Scripts and answers: `Dropbox/ai/bake-offs/oracle/2026-12-31-whole-conversation-private/`. The conversations are
private and stay outside GitHub.
