# Handoff — #768: Oracle does not yet use the verified reading of the core process chart

## 1. Goal
Oracle should answer questions about POP Creations' core item process chart
(the swimlane chart "Pop Creations Flow 12112025") from a reading verified as
correct, citing it. Issue: https://github.com/u2giants/theoracle/issues/768

## 2. State right now (2026-12-06 2:25 PM EST)
- The chart is a source in Oracle: `cmap.source` id `b74375da-4232-45f9-83d7-beb9bd5bc7b0`.
  Oracle's own earlier reading of it noted that some arrows were hard to trace.
- On 2026-12-03, Gemini 4 Hydrogen (`agy` CLI, model "Gemini 4 Hydrogen (High)")
  read the full-resolution chart and wrote a report covering lanes, every box,
  every arrow, the journey, loops, hand-offs, approvals and unclear points. Its
  71 arrows matched a hand-made answer key 71/71, with 0 wrong.
- The report was uploaded through the brain `POST /sources` as source
  `ab2351ec-d12e-44c1-ba0d-3c6c7e75ba8c`, kind text,
  title "Core item process chart - full reading (Gemini 4 Hydrogen, 71/71 arrows checked)".
  Settings: source_role observed_practice, effective_date 2025-12-11.
- All four of its jobs are done: read_source, classify_extract, relations, decisions.
  I moved them to the front of the queue by back-dating `created_at`.
  The source's `read_state` is **partial**.
- Live check at 2:22 PM EST on 2026-12-06: `POST /answer` with "What happens after
  the PPS audit fails, and who reviews the audit?". Oracle said it has no
  "PPS audit" data and did **not** cite `ab2351ec`. According to the chart,
  Gina reviews the audit, and a failed audit goes to Re-sampling at the
  factory and loops back to the PPS Audit.

## 3. What is unfinished
Oracle has processed the reading but does not retrieve or cite it.

## 4. Exact next action
1. Find out why `read_state` is `partial`. Check `read_notes` and `read_error` on
   the source, and the chunk count in `cmap.chunk` (it was 28 on 2026-12-03).
2. Find out why answers do not retrieve it. Check whether its chunks have
   embeddings, and whether the answer path filters on read_state or source_role.
3. Fix the cause in code through a PR. Do not hand-edit rows.
4. Ask the PPS question again and confirm the answer cites `ab2351ec`.

## 5. Done when
A live `/answer` on the PPS-audit question cites source `ab2351ec`, names Gina
as the audit reviewer, and describes the re-sampling loop.

## 6. What was tried
- Bumping job priority worked; all jobs finished. Answers still do not cite it.

## 7. Related facts
- Model results on the same chart (71 arrows) are on #768. These seven models
  scored 71/71: Claude Sonnet 5.5, Claude Opus 5.5, Claude Fable 5.2, GPT 6.2 Astra,
  GPT 6.2 Sol, Gemini 4 Hydrogen, Gemini 4 Neon.
- GLM 5.4 on the z.ai coding plan never answered (timed out or rate-limited).
- The test harness is kept off-repo on edge-dev3 (`~/.cache/flowimg`); it is not needed for the next step.

## 8. Risks
None to production data. The reading is a separate source; the original chart is unchanged.

## 9. Owner / successor
The next Oracle session on #768. Delete this file once step 5 is proven.
