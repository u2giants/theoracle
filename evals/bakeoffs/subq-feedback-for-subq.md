---
summary: "Feedback written for SubQ (the vendor) on Savant 1.4 and Snap 1.2: how Oracle uses Savant, the concurrency we need, strengths, weaknesses, comparison with GPT-6 Luna and Claude Haiku, and what we want from their models."
kind: archive
status: open
read-when: sending feedback to SubQ, or deciding whether to keep Savant after the free week
---

# SubQ feedback from POP Creations (Oracle), December 2026

As of 2026-12-08.

Savant 1.4 now runs one production step for us, and it is the best model we tested for that step. Concurrency, not quality, is what keeps us from using it more.

## What we use SubQ for

Savant 1.4 does knowledge extraction in Oracle, POP Creations' company-knowledge system. Oracle reads years of company email, chats, documents and project records. It turns them into a searchable map of people, products, customers, processes and decisions.

The pipeline runs about ten model steps per document. Savant runs one of them in production: extraction. Each passage of text goes in, and Savant returns a JSON list of the entities, facts and relationships it contains. We moved this step to Savant on 2026-12-07 after it won a blind test against our previous extraction model.

The other steps stay on their current models for now. Those steps are filtering threads, matching names to known entities, relationship mapping, finding contradictions, process maps, summary reports and answer grading.

During the free week, our engineering sessions also use Savant for reviews, analysis, drafting and evaluation runs.

## How many simultaneous calls we would use

We would use about 50 Savant calls at once on a steady basis, with bursts to 100. We also need a separate 5 to 10 for interactive work. Today our whole company gets 10, which we measured on 2026-12-07: of 30 simultaneous calls, 10 were accepted and 20 got HTTP 429.

The reason is backlog. On 2026-12-08, 757 documents were queued for extraction. The documents we measured ran about 100 passages each, and a Savant extraction call takes a median of 99 seconds. That is roughly 2,000 hours of call time.

| Simultaneous calls | Time to clear the current backlog |
| --- | --- |
| 8 (what our pipeline uses today) | about 11 days |
| 50 | about 2 days |
| 100 | about 1 day |

New documents arrive every day, so the queue never stays empty. With 10 calls shared by the whole company, an engineer's one-off prompt waited 9 minutes for a free slot and then gave up. Our pipeline now holds back 2 of the 10 for people, which slows extraction further.

## Strengths

- **Best extraction quality we tested.** In a blind test on 9 real passages, Savant scored 6.6 out of 10 against 5.7 for our previous extraction model (GLM 5.3 Flash). It won 6, lost 2 and tied 1, with no invented facts.
- **Reliable in production.** Its first night of live extraction produced 489 passages with 2 failures: one reply was not valid JSON, and one call timed out waiting for a slot.
- **Overall quality on par with our main model.** Across 89 blind pairs covering nine pipeline steps, Savant averaged 7.0 against 7.1 for GPT-6 Luna (29 wins, 31 losses, 29 ties).
- **Strong on long, open-ended writing.** It won community summary reports 6 to 3 (7.1 against 6.4) and intake triage 4 to 2 (7.4 against 7.0).
- **Much faster than in our first test.** On 2026-12-02, 66 of 100 calls failed. On 2026-12-07, 89 of 90 were answered, with a median of 23 seconds.
- **Snap is very fast.** Snap 1.2 answered in about 0.1 seconds.

## Weaknesses

The concurrency limit is the one problem that blocks us. The rest are real but would not stop us from adopting Savant. They are listed from most to least serious.

| Shortfall | What we saw | What would fix it for us |
| --- | --- | --- |
| Only 10 simultaneous calls per company (blocker) | 30 simultaneous calls gave 10 accepted and 20 rejected (HTTP 429). One engineer's prompt was rejected for 9 minutes while extraction held every slot. | 50 steady and 100 burst for batch work, or limits set per key. Failing that, a queue that waits rather than rejecting at once. |
| Invents facts more often (major) | 26 unsupported claims in 89 blind pairs, against 6 for GPT-6 Luna. Worst in summary reports (13 against 1) and process maps (8 against 1). | Stick to the supplied context when the prompt says to use only that context. |
| Slow on long JSON outputs (major) | Median seconds per call, Savant against incumbent: extraction 99 against 3, relationships 75 against 16, message relationships 56 against 24, process maps 28 against 12, reports 26 against 11. | Faster output on long structured replies. |
| Rejects temperature 0 (major) | Every call failed with HTTP 400 "'temperature' must be 1". Our pipeline sends 0 for repeatable extraction. 208 passages failed before we switched back and changed our code. | Accept 0, or ignore it with a warning, as other OpenAI-style APIs do. |
| JSON mode not guaranteed (minor) | 1 of about 490 extraction replies was invalid JSON, even with JSON mode on and one retry. | Guarantee valid JSON in JSON mode. |
| Weaker at picking the right match (minor) | Choosing the correct known entity from a candidate list: lost 1 to 6 against GPT-6 Luna (7.3 against 8.5). | Better disambiguation among close candidates. |
| Snap thread triage misses knowledge (minor) | Snap matched our triage verdict on 5 of 10 threads, and marked 4 of 6 knowledge-bearing threads as droppable. | Better calibration between business knowledge and routine chatter. |
| No embedding model | We could not test our embedding step. | An embedding model would let us test SubQ for search too. |

## Comparison with GPT-6 Luna and Claude Haiku

Savant matches GPT-6 Luna on quality overall. It invents facts about four times as often and is 2 to 30 times slower per call. Against Claude Haiku, it scored higher on our question-answering test but made 2 unsupported claims where Haiku made none.

We ran each test on real Oracle inputs, built with each step's own production prompts. Claude Haiku graded every pair blind, with the two answers shuffled and the model names hidden. The scores are out of 10. Wins, losses and ties are Savant's.

| Step | Compared with | Savant W/L/T | Score: Savant vs other | Invented facts: Savant vs other | Median seconds: Savant vs other |
| --- | --- | --- | --- | --- | --- |
| Extraction | GLM 5.3 Flash | 6/2/1 | 6.6 vs 5.7 | 0 vs 1 | 99 vs 3 |
| Summary reports | GPT-6 Luna | 6/3/1 | 7.1 vs 6.4 | 13 vs 1 | 26 vs 11 |
| Intake triage | GPT-6 Luna | 4/2/4 | 7.4 vs 7.0 | 1 vs 0 | 8 vs 2 |
| Message relationships | GPT-6 Luna | 3/2/5 | 7.7 vs 7.8 | 0 vs 1 | 56 vs 24 |
| Contradictions | GPT-6 Luna | 2/2/6 | 6.4 vs 6.4 | 1 vs 1 | 8 vs 2 |
| Answer grading | GPT-6 Luna | 2/2/6 | 7.0 vs 7.3 | 0 vs 0 | 7 vs 2 |
| Relationships | GPT-6 Luna | 2/6/2 | 7.4 vs 7.8 | 2 vs 0 | 75 vs 16 |
| Process maps | GPT-6 Luna | 3/6/1 | 6.0 vs 6.7 | 8 vs 1 | 28 vs 12 |
| Entity matching | GPT-6 Luna | 1/6/3 | 7.3 vs 8.5 | 1 vs 1 | 5 vs 2 |
| Question answering (21 test questions) | Claude Haiku 5.5 | n/a | 0.63 vs 0.57 (share correct) | 2 vs 0 | not measured |
| **All nine pipeline steps** | GPT-6 Luna / GLM | 29/31/29 | 7.0 vs 7.1 | 26 vs 6 | 23 overall |

Our conclusion: Savant is the better choice where the output is long and open-ended and errors can be checked later, as in extraction. GPT-6 Luna remains the better choice where precision matters most, such as matching entities and mapping processes.

## What we would like from your models

These would make Savant useful for more of our pipeline, not only extraction.

1. **A strict grounded mode.** Add a switch that limits answers to the supplied text and cites the passage behind each claim. If the text does not support a claim, the model should leave it out. This alone would let us try Savant for summary reports and process maps, where it now invents 13 and 8 facts against Luna's 1 each.
2. **Schema-enforced output.** Accept a JSON Schema and guarantee the reply matches it, not just that it parses. Our extraction, relationship and grading steps all return fixed shapes.
3. **Faster long outputs.** Our extraction replies are long JSON lists. Cutting the 99-second median toward 10 to 20 seconds would matter more to us than any quality gain.
4. **Repeatable results.** Support temperature 0 or a seed, so the same passage gives the same extraction. We re-run documents and need stable output to compare runs.
5. **Discounted repeated prompts.** Every extraction call carries the same long instructions. Cheaper, faster handling of a repeated prompt prefix, as other providers offer, would cut both cost and wait time.
6. **Whole-document context.** We split documents into about 100 passages because extraction is per passage. A model that reads a whole document in one call and keeps names consistent across it would reduce both call count and duplicate entities.
7. **Confidence per extracted fact.** A score on each fact would let us send only low-confidence ones to a second check.
8. **Better entity disambiguation.** We need a reliable choice among close candidates, such as two customers with similar names or a product and its licensed variant. Savant lost this step 1 to 6.
9. **A tunable Snap.** Let us give Snap our own labels and a few dozen examples, and return a confidence score. That would make it usable as our fast first-pass filter, where today it agrees with us only 5 times in 10.
10. **An embedding model.** It would let us test SubQ for search and duplicate detection too, so we could use one provider for more of the pipeline.
11. **Fine-tuning on our verified answers.** We keep a growing set of human-checked extractions and answers. Training on them would raise quality on our own business vocabulary.

## API requests

- **Send `Retry-After` and `x-ratelimit-*` headers on HTTP 429.** Today a rejected call says nothing about when to retry, so our clients have to guess.
- **Accept any temperature and `top_p` value.** Treat them as hints instead of returning HTTP 400.
- **Publish limits per key and show live usage.** That would let one company split its capacity between batch work and people.
- **Offer a batch endpoint at a lower priority.** We would accept answers within hours for most of our backlog, in exchange for higher volume.
