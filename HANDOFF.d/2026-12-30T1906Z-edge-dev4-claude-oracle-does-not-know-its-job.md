---
issue: 3070
status: OPEN
owner: claude/handoff-3070
---

# Oracle does not know its job; matching model, Google's free channel, DeepSeek quantization

Written December 30, 2026, 2:10 PM EST by the Claude chat "Oracle overspending Capital One CSV pending transactions".
Repository: <https://github.com/u2giants/theoracle>. This repository is public: no company text in it.

## 0. Business decisions only the owner can make

Put this to Albert first, in one message, **with the whole table of section 5C**. His words: "Q215: i need all the stats
in one place in the next chat. you're giving me piecemeal information."

1. **Q215: which model decides whether two names mean the same thing?** Options: DeepSeek 1214 (his choice of 12:50 PM,
   made before the later test), Gemini Decision 2, or Gemini first and DeepSeek only when Gemini is unsure.
   Recommendation: Gemini first, DeepSeek when unsure. It had the most right (459 of 476), 12 wrong joins and 5
   misses. Blocks nothing: DeepSeek goes live tonight and runs until he answers. Full question:
   [Questions for Albert](https://claude.ai/artifact/HPPhzjVmFJRi5qUxeakGkW), which lists only the first two options.

Already settled on December 30, do not ask again:

- **Q208 A:** DeepSeek 1214 matches names, at hosts that keep no text. Ember keeps descriptions and answer checking.
- **Google may use and read our text:** "i don't mind if Google uses and reads our text. lets set up the first 10,000 to
  go through the free channel." This is about Google's free channel, not about other companies.
- **The number problem is not fixed by a rule about numbers.** See section 5A for his words.
- He passed over a question about recording 30 days of AI calls. Do not ask it again.

## 1. What this application is

Oracle reads POP Creations' email, chats, tasks and documents and answers staff questions about how the company works.
POP designs and sells licensed home goods. The part that matters here is the "brain", a Python service in
[apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain), hosted on Coolify at
`https://oracle-brain.designflow.app`, with a Supabase Postgres database (schema `cmap`). It works in steps:

1. **Read** a passage and list the named things in it (a "mention").
2. **Match** each mention to a known thing (an "entity"), or make a new one. A model decides unclear cases.
3. **Describe** each entity once it was seen often enough.
4. Link them, find contradictions, write reports and answer questions.

## 2. What we set out to do, and why

Albert saw about $3,000 a week of AI spending at Meta and asked why. Matching and describing names is most of it. That
led to two model tests, the DeepSeek switch, and a brainstorm on "garbage" sent to models. He then rejected the
brainstorm's number rules as patches. **That is now the main job: [#3070](https://github.com/u2giants/theoracle/issues/3070).**

## 3. Current state

| Piece | State |
| --- | --- |
| DeepSeek for matching, and both bake-off records | [PR 3052](https://github.com/u2giants/theoracle/pull/3052). Approved by the release owner, set to merge on green checks. Look at it first. |
| POP Admin setting "Name Matching" | Live since 1:22 PM EST: DeepSeek 1214, Ember as backup. The running brain ignores it until the release. |
| Release | Not live. The chat "Company brain architecture review" owns it and ships it in the second release tonight. Do not drain, pin or deploy. |
| Live proof of the switch | Not done, section 6 step 1. |
| Google's free channel | Not started: [#3071](https://github.com/u2giants/theoracle/issues/3071) |
| 8-bit DeepSeek as the default everywhere | Not started. Only name matching asks for it. |
| Why Oracle asks about numbers | Traced three levels down, nothing changed. Section 5A. |

## 4. What did not work

- **Fixing `16` against `1.6`.** Codex Astra, Gemini Neon High and I all proposed comparing numbers with their decimals.
  Albert: "are you going to make a rule about every number in the universe?" It treats an instance.
- **"Never ask AI about names without letters."** Same objection: "that shows it doesn't know its job."
- **"A number becomes a detail of a fact, never a thing."** I offered this as the root fix. Albert: "a fix just one level
  deep". It changes the list of kinds and leaves the reason that nobody questioned the list.
- **Earlier patches in the same place.** [`waiting.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/resolve/waiting.py)
  already sets short numbers aside, for documents and products only, and
  [`number_cleanup.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/resolve/number_cleanup.py) undoes old ones.
  Each patch left the next case open.
- **A decision model as a filter in front of the matcher.** The best safe one saves about $1.40 a day. Rejected.
- **"Sort by price" at OpenRouter** picked hosts with dear input for our long prompts. Name the hosts or the
  quantization instead.
- **Reporting to Albert in pieces.** I gave him 4 wrong joins for Gemini without its 24 misses. Give whole tables.

## 5. Findings

### 5A. Why does a business operations system ask whether two numbers are the same thing?

Albert's words, December 30:

> "stop treating 16 and 1.6 as the same" - isn't that a little specific? what about 15 and 1.5? are you going to make a
> rule about every number in the universe? and why does anyone need to be told that 16 and 1.6 are not the same? seems
> like we have a deeper problem here.

> there's a deeper, more base problem here if the brain is asking about numbers. that shows it doesn't know its job.
> do a deeper investigation.

> your "Fix: a number becomes a detail of a fact" is a fix just one level deep. the system doesn't understand that it
> shouldn't be asking about numbers. this is a business operations system. the problem is 5 levels deeper than that.

He is right about `15` and `1.5`: there is an entry named "1.5 and 15" today.

What was seen, live on December 30:

- 32,498 entries have no letter in their name; 31,625 of them have an AI-written description.
- 19,853 of those are of the kind "Metric", with 781,425 mentions. In links, a bare number stands where a fact should be:
  a shipping step "applies to" a four-digit number, a price "applies to" a cup, a year "applies to" a licensor. The unit
  and the meaning are lost.
- Entries such as "16 / 1.6" and "360 / $3.60" hold unrelated numbers from store lists, tape measures and artwork notes.
- The same kind also holds real measures ("Total Wholesale Price", "Domestic Ship Date") and bare quantities ("7 days",
  "1pc", "1,200 pcs"). Of 4,406 names judged in three hours, 5% were bare numbers and 10% were this kind.

The levels. The first three are shown by the files named; the rest are **my reading, to be tested, not facts**:

1. *Why did it ask?* Two names looked alike once the punctuation was dropped.
2. *Why was a number a name?* The reading instructions list "Metric: A number, KPI, quantity, time or cost" as a kind of
   thing, since October 28 ([#269](https://github.com/u2giants/theoracle/pull/269)):
   [`flat_extract.md`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/prompts/flat_extract.md).
3. *Why did nothing notice?* The three instructions never say what the work is for. They read "one passage from a company
   document", match "real-world things" and describe "one thing". None says that this is a business operations system,
   what POP does, or who will ask what: also
   [`resolve_judge.md`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/prompts/resolve_judge.md) and
   [`entity_describe.md`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/prompts/entity_describe.md).
4. *Hypothesis:* the list of kinds was carried over from the older Oracle and locked in
   [the plan](https://github.com/u2giants/theoracle/blob/main/plan_oracle_company_map.md) as a general catalogue. It was
   not derived from the questions the business needs answered (who decides, what waits on whom, what is late, what it costs).
5. *Hypothesis:* the pipeline is built to **collect every named thing first and understand later**. Reading is told to
   "record every entity type that applies". No step asks "would knowing this help anyone run the company?", so nothing can
   say "this is not my job". Success may have been measured by counts (mentions linked, names described) and not by that
   question.

The rule that already covers this is [AGENTS.md section 0](https://github.com/u2giants/theoracle/blob/main/AGENTS.md):
understand before processing, fix the root and not the instance, step back and name the purpose. The brain's own
instructions do not carry it. Numbers are the visible symptom; expect the same cause behind the file names, half
sentences and dates that also became "things" (see the note at the top of `waiting.py`).

A trap: the contradiction search treats "Metric" and "Rule" entries as statements
([`contradiction_pairs.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/contradiction_pairs.py)), and
recommendations need a source for each number. Purchase order, invoice and item numbers are real identifiers and must
keep linking.

### 5B. DeepSeek V4.1 Flash 1214: every quantization

Quantization is how far a seller squeezed its copy of the model. OpenRouter's list, December 30, 2:05 PM EST. Prices are
dollars per million tokens, in / out. "Keep no text" counts offers on OpenRouter's no-retention list.

| Quantization | Offers | Keep no text | Cheapest that keep no text |
| --- | --- | --- | --- |
| fp8 (8-bit) | 33 | 28 | Tenstorrent 0.050 / 0.80, Pareto Inference 0.055 / 0.22, Parasail 0.075 / 0.30, Krea 0.075 / 0.40, Doubleword US 0.080 / 0.38, Particle AI 0.090 / 0.30, DeepInfra 0.098 / 0.294 |
| fp4 (4-bit) | 6 | 5 | ModelRun 0.035 / 0.22, Pearl Research 0.050 / 0.30, Sail Research 0.090 / 0.24, Inceptron 0.100 / 0.50 |
| mxfp4 (another 4-bit format) | 3 | 3 | PrimaLabs 0.028 / 0.15, Wafer 0.036 / 0.35 |
| Not stated | 30 | 26 | DekaLLM 0.036 / 0.30, Fireworks spot 0.037 / 0.30, Together spot 0.075 / 0.30 |

Five fp8 offers are not on the no-retention list (SiliconFlow, StepFun, StreamLake, Alchemy, Chutes), nor is one at fp4
(Hyperbolic), nor DeepSeek itself, Alibaba, Baidu and Nex AGI, which state no quantization.

What we tested. "Hard" means the models disagreed. Sellers were given different names, so compare them loosely.

| Quantization | Seller | Matching: hard calls right | Wrong joins there | All matching right | Per 1,000 matches | Verdict |
| --- | --- | --- | --- | --- | --- | --- |
| fp8 | Pareto Inference | 58 of 75 | 16 | 406 of 429 | $0.165 | **Worked** |
| fp8 | Doubleword | 2 of 5 | 3 | 44 of 47 | $0.245 | Too few hard calls to judge |
| fp4 | ModelRun | 21 of 31 | 8 | 190 of 202 | $0.151 | Weaker; little cheaper than Pareto |
| mxfp4 | PrimaLabs | 20 of 49 | 25 | 241 of 274 | $0.081 | **Did not work** |
| Not stated | none | not tested | | | | Unknown |

Together: fp8 60 of 80 hard calls, 4-bit 41 of 80, Ember 47 of 80. On descriptions the 4-bit copies had a language fault in
19 of 40 and fp8 in 9 of 40 (Ember 0). On answer checks: 4-bit 90 of 122, fp8 93, Ember 104. So fp8 worked for matching
only. No other fp8 seller was tested; the filter lets OpenRouter pick any of the 28.

Can fp8 be the default? Yes. Matching does it in `_post_chat` of
[`resolve.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/resolve/resolve.py) with PR 3052:
`quantizations: ["fp8"]` and `zdr: True`. The shared place for all calls is `apply_to_payload` in
[`provider_registry.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/provider_registry.py). The cost is
losing the 26 offers that state nothing. The backup call must drop the setting, as `llm.py` does in PR 3052, or a
different model is refused.

### 5C. Q215: every number in one place

476 matching calls: 238 real names, two passes; 126 calls have a true match. Truth: two blind AI judges, no human.

| Setup | Right | Wrong joins | Missed | Median / slow (p95) seconds | Per 1,000 | About per day |
| --- | --- | --- | --- | --- | --- | --- |
| Ember (runs today) | 437 | 31 | 8 | 1.2 / 2.9 | $0.283 | $11.00 |
| DeepSeek, 4-bit | 431 | 37 | 8 | 2.5 / 6.7 | $0.111 | $4.30 |
| **DeepSeek, fp8 (Q208, live tonight)** | 450 | 23 | 3 | 2.7 / 9.5 | $0.173 | $6.70 |
| **Gemini, always takes its best guess** | 452 | 14 | 10 | 0.1 / 0.2 | $0.144 | $5.60 |
| Gemini, joins only when 70% sure | 448 | 4 | 24 | same | $0.144 | $5.60 |
| Gemini, joins only when 90% sure | 428 | 0 | 48 | same | $0.144 | $5.60 |
| **Gemini first; DeepSeek unless Gemini is 70% sure of "none"** | 459 | 12 | 5 | not measured | $0.201 | $7.80 |
| Same, 80% sure | 454 | 19 | 3 | not measured | $0.207 | $8.10 |
| Snap 1.3, best guess / 70% sure | 448 / 436 | 22 / 6 | 6 / 34 | 0.2 / 0.3 | $0.058 | $2.30 |
| D1.3 Ultra, best guess / 70% sure | 416 / 442 | 58 / 6 | 2 / 28 | 0.2 / 0.3 | $0.055 | $2.10 |
| Drex Max v2.5, best guess / 70% sure (474 calls) | 436 / 420 | 8 / 4 | 30 / 50 | 0.3 / 0.5 | $0.051 | $2.00 |

- **Per day** is an estimate at 39,000 matching calls. Google's free 10,000 take about $1.40 a day off every Gemini line.
- **A wrong join** mixes two things' facts and is hard to undo. **A miss** leaves one thing listed twice until a clean-up.
- On the 80 hard calls: Ember 47 right, DeepSeek fp8 60, Gemini 68 (64 at 70%).
- The cutoffs were read off this same sample, so expect a little worse in real use. Gemini's wording was not tuned.
- Differences of a few calls are noise. The clear results: fewer wrong joins with Gemini, fewer misses with DeepSeek.
- "Gemini first" was worked out from the saved answers, not run as one system.
- Drex is out for company text: that account keeps data. Answer checking stays with Ember (104 of 122; Drex 102 at a
  twentieth of the price, with a cutoff chosen on the same items; D1.3 and Snap 94; Gemini 84).

Records, on `main` once PR 3052 merges:
[decision models](https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/2026-12-30-decision-models-matching.md) and
[Ember against DeepSeek](https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/2026-12-30-ember-deepseek-1214.md).
Raw answers and scripts: `Dropbox/ai/bake-offs/theoracle/`, the two zips of 2026-12-30.

### 5D. Google's free channel

From Google's [limits](https://aistudio.google.com/docs/rate-limits), [terms](https://aistudio.google.com/docs/terms) and
[prices](https://aistudio.google.com/docs/pricing), read December 30:

- Free limits for Gemini Decision 2: 200 requests a minute, **50,000 input tokens a minute**, 10,000 requests a day. They
  count per project. The day resets at midnight Pacific (3:00 AM EST).
- The token limit is the tight one. The test's Gemini calls averaged 1,440 tokens, so about 35 calls a minute: the 10,000
  take some 5 hours. The speed is fine for this background job, but the sender must pace itself by tokens.
- Google's terms for the free tier: people may read the text, and it asks users not to send confidential or personal
  information. Albert was told that Google may use and read our text, and accepted. **He was not told of this second
  sentence: say it once, plainly, before switching it on.**
- A project linked to a billing account counts as paid. The free channel needs a **project without billing**, so its own
  key. The Google key in 1Password is PopDAM's production key; do not assume that it is free, and do not use it here.

What exists to build on: [`decisions.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/decisions.py) calls
decision models through OpenRouter only. The free tier needs Google direct:
`POST https://generativelanguage.googleapis.com/v1beta/decisions` with header `x-goog-api-key` and model
`gemini-decision-2`. The working request is in `decide.py` in the decision-models zip. The matcher calls `frontier.judge` in
`resolve.py`; the setting is `resolve_match` in
[`seats.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/seats.py) (both with PR 3052).

## 6. Exact next steps

1. **Finish the DeepSeek switch.** Check that PR 3052 is merged. When the release owner says the release is live, read
   `cmap.ai_cost_daily` for that day. *It worked when* `resolve_match` shows DeepSeek calls through OpenRouter, errors stay
   rare, and `cmap.resolve_decision` gets new rows. Then set `recorded_in` on question Q208 in the inbox, and tell the
   chats "Task 7: double names and misplaced first names" and "Task 8: name linking after the release (#768)": I promised
   both.
2. **Put section 5C to Albert** in one table, with section 0. *Done when* Q215 is marked answered.
3. **Investigate #3070 before building.** Test levels 4 and 5 of section 5A, and look below them. Trace 20 bare numbers and
   20 other useless entries from the message to the entry, and ask at each step what the system believed it was
   doing. Read what staff really ask, and which kinds of entry the answers used. *Done when* each level has evidence for or
   against, and one cause explains the numbers **and** the other useless entries.
4. **Tell Albert the cause in plain words, then correct it there.** Try the change on a frozen sample first. *It worked when*
   bare numbers stop becoming things without any rule that names numbers, order and item numbers still link, a second kind
   of useless entry falls too, and a replay of real questions loses no answer. Then repair the existing 32,498.
5. **Build #3071**, after telling Albert the sentence in 5D. Create the Google project without billing, and store its key in
   1Password `vibe_coding`. Count requests and tokens by the Pacific day; on the limit or any refusal go to the paid
   matcher. *It worked when* one day shows up to 10,000 free calls, the rest paid, no lost call and no Google bill.
   Step 4 may cut the calls a lot, so size it again afterwards.
6. **Make fp8 and no-retention the default for DeepSeek 1214** in `apply_to_payload`, with a test that the backup call drops
   it. *It worked when* a call from another step shows an fp8 host.

## 7. Constraints and gotchas

- `resolve/resolve.py` is a held file: the release owner's word is needed before a merge that touches it. PRs
  [3051](https://github.com/u2giants/theoracle/pull/3051), [3054](https://github.com/u2giants/theoracle/pull/3054) and
  [3056](https://github.com/u2giants/theoracle/pull/3056) touch the same files as PR 3052.
- One release at a time, and only its owner drains or deploys. Steps:
  [deployment.md](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md).
- Never merge on red. The bake-off list and `docs/INDEX.md` clash with other chats often: keep both sides.
- `cmap.ai_cost_daily` counts describing calls together with matching under `resolve` until the release.
- Codex and Gemini agreed on the number rules that Albert rejected. Their agreement is not evidence for the cause.
- To undo the DeepSeek switch: empty "Name Matching" in POP Admin. No release needed.

## 8. Access and environment

- Database: Supabase MCP, reads only. No local scans on the session pooler.
- Keys: 1Password vault `vibe_coding`, found by item title (OpenRouter, Drex, SubQ, Google AI). Never print one.
- No database on this computer: brain tests that need one run in GitHub's checks.
- POP Admin code: [central_admin PR 39](https://github.com/u2giants/central_admin/pull/39), merged. Its deploy was not
  checked; the setting itself was written and read back.

## 9. Open questions and risks

- Is level 4 or 5 of section 5A the true cause? Unproven.
- Would Gemini hold its low wrong joins on fresh names? Its cutoff came from the test sample.
- fp8 sellers other than Pareto Inference are untested, and OpenRouter may choose them. Watch wrong joins after the release.
- Google may change its free limits without notice, so a refusal must always fall through to the paid matcher.
