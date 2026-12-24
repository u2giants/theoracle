---
summary: "38-function, 1,140-pair blind bake-off of Meta Muse Ember 1.1 vs Oracle incumbents (GPT-6 Luna, Haiku 5.5, GLM-5.3-Flash), judged by Opus 5.5 and Gemini 4. Corrected 2026-12-24: several tasks did not test production inputs."
kind: archive
status: done
read-when: evaluating Muse Ember 1.1 for any Oracle model seat or reviewing December 2026 model bake-off evidence
---

# Muse Ember 1.1 Comprehensive Bake-off (2026-12-09)

## Correction (2026-12-24, #1146)

A code review found faults in how this comparison was built and scored. The votes and scores below are the ones recorded on 2026-12-09. The raw prompts, outputs and judgments were kept only in one machine's scratch folder and were not archived, so nothing here can be recalculated. Read the results with these limits:

| Results | What was wrong | Use them as |
|---|---|---|
| `answer_local`, `answer_global` | Passages were labelled with source IDs, not the passage IDs production cites. When few passages matched the question, random ones replaced them. | Not evidence for choosing an answer model |
| `relations_messages_audit`, `relations_messages_gate` | Both were given stored connections in a different format from the one production passes between its steps. | Not evidence |
| `process_pass`, `community_report` | The evidence lacked quotes (`process_pass`) or source IDs (`community_report`) that production supplies, which can inflate invented-fact counts. | Not evidence |
| `interview_followup`, `interview_converse`, `interview_clarify` | Speaker names and extracted facts were picked independently of the conversation, and some replies were paired with a question they did not answer. | Not evidence |
| `support_check`, `support_rewrite` | The evidence was matched by source title and may not contain the quote the sentence cites. | Constructed examples only |
| `flat_extract` exact spans | The check looked for each quote anywhere in the passage, ignoring capitals and the positions returned, and skipped entries with no text. | "Quote text found in the passage", never "exact span" |
| `intake_gate` match with production | Both drop categories counted as dropped, while production can keep either. | Not evidence (the judges' votes are unaffected) |
| Every task with long inputs | Judges saw long prompts and outputs with the middle removed, so correct statements could count as invented. | Weak on invented facts |
| Every task | Withdrawn messages were not excluded. Token limits were each provider's maximum, not production's. | Speed and reliability apply only to those limits |

The recommendations and verdicts below are therefore historical, not a reason to seat a model. Any seat whose choice rests on a "not evidence" row needs its own test on production inputs before that choice is cited as proven.

The five scripts that built and scored this comparison were removed on 2026-12-24. They could not reproduce it, carried the faults above, and read production through a connection now reserved for the brain. They remain [in the repository history](https://github.com/u2giants/theoracle/tree/9894e902bc091deb0610f51a653eab78313fe1ef/evals/bakeoffs/muse_ember) as the record of the settings used. Start a new comparison from [the bake-off specification](MODEL_BAKEOFF_SPEC.md).

## Scope & Live Seat Coverage
- **Challenger**: `muse-ember-1.1` via Meta direct API (`reasoning_effort="low"`, `max_tokens=16000`, 14 concurrent).
- **Incumbents tested (every active Oracle function on Luna, Haiku, or GLM)**:
  - `openai/gpt-6-luna`: 23 functions across 8 seats (`relations_messages`, `intake_gate`, `resolve`, `contradictions`, `process`, `reports`, `recommend`, `grade`), 690 real pairs.
  - `anthropic/claude-haiku-5.5`: 9 functions across 2 seats (`answer`, `converse`), 270 real pairs.
  - `z-ai/glm-5.3-flash`: 6 functions on `flat`, 180 real pairs.
- **Not in active production seats**:
  - **DeepSeek**: 0 active production seats (listed only in `apps/brain/brain/intake/sizing.py` benchmark table).
  - **SubQ Savant**: 0 active production seats (`flat` reverted from `subq/subq-savant-1.4` to `z-ai/glm-5.3-flash` on 2026-12-08; live probe timed out at 45 s on 2026-12-09).
- **Judges**: Blind A/B (coin-flipped per item) judged independently by **Claude Opus 5.5 (`medium`)** and **Gemini 4 Neon**.

## Overall & Incumbent-Family Summary

- **Total pairs**: 1140 | **Inter-judge exact agreement**: 80.8% | **Hard conflicts**: 13.3% | **Cohen's kappa**: 0.709
- **Opus 5.5 medium overall**: Ember 441W / 335L / 364T | mean 7.72 vs 7.53 | invented facts 210 vs 230
- **Gemini 4 Neon overall**: Ember 460W / 315L / 365T | mean 8.52 vs 8.17 | invented facts 75 vs 104

## Seat-Level Recommendations as recorded on 2026-12-09 (see Correction)

- **Switch `flat` (GLM-5.3-Flash → Muse Ember 1.1)**: Clear win across both judges (Opus 66W/28L/86T, +0.62; Neon 66W/25L/89T, +0.72; `flat_extract` 28-2 / 30-0, quote text found in the passage 607/607 vs 559/563, half the invented facts). Requires allowlisting `reasoning_effort` for Meta in `apps/brain/brain/llm.py` and updating `BRAIN_META_API_KEY` on Coolify.
- **Candidate Luna seats to switch (`grade`, `contradictions`)**: Ember beats or matches Luna on both judges (`grade` 12-5-133 both judges; `contradictions` 16-7-7 Opus / 13-11-6 Neon) with equal or lower invented facts, except `eval_grade`, where Opus counted 2 for Ember and 0 for Luna.
- **Keep Haiku on `answer` and `converse` as whole seats (or split per-function)**: Ember wins overall vs Haiku (Opus 125-91-54, Neon 142-74-54) and dominates `answer_global`, `interview_followup` (0 vs 5 invented names), `translate_question`, `profile_split`, and `interview_converse`, **but** Haiku still leads on flagship `answer_local` (13-17 Opus, 12-18 Neon) and `interview_clarify` (invented facts 22 vs 14).
- **Keep Luna on `relations_messages`, `intake_gate`, `resolve`, `process`, `reports`, `recommend`**: Statistical tie overall vs Luna (Opus 250-216-224, Neon 252-216-222), with Ember inventing more facts on long synthesis (`process_pass` 32 vs 5, `community_report` 45 vs 16, `recommend` 10 vs 1) and losing core extraction/vetting (`relations_messages`, `relations_messages_audit`, `function_assign_msg`, `eval_draft`, `knowledge_check`, `resolve_judge`).

### By Incumbent Family

| Incumbent | Pairs | Opus W/L/T (Ember vs Inc) | Opus Mean | Opus Inv | Neon W/L/T (Ember vs Inc) | Neon Mean | Neon Inv |
|---|---:|---|---:|---:|---|---:|---:|
| `anthropic/claude-haiku-5.5` | 270 | 125/91/54 | 7.6 vs 7.27 | 54 vs 87 | 142/74/54 | 8.41 vs 7.73 | 9 vs 36 |
| `openai/gpt-6-luna` | 690 | 250/216/224 | 7.66 vs 7.64 | 136 vs 104 | 252/216/222 | 8.41 vs 8.29 | 58 vs 51 |
| `z-ai/glm-5.3-flash` | 180 | 66/28/86 | 8.14 vs 7.52 | 20 vs 39 | 66/25/89 | 9.08 vs 8.36 | 8 vs 17 |

### By Seat

| Seat | Pairs | Opus W/L/T | Opus Mean | Neon W/L/T | Neon Mean |
|---|---:|---|---:|---|---:|
| `answer` | 210 | 99/63/48 | 7.81 vs 7.36 | 109/51/50 | 8.53 vs 7.75 |
| `contradictions` | 30 | 16/7/7 | 7.7 vs 7.37 | 13/11/6 | 8.57 vs 8.43 |
| `converse` | 60 | 26/28/6 | 6.85 vs 6.98 | 33/23/4 | 8.0 vs 7.65 |
| `flat` | 180 | 66/28/86 | 8.14 vs 7.52 | 66/25/89 | 9.08 vs 8.36 |
| `grade` | 150 | 12/5/133 | 9.14 vs 8.88 | 12/5/133 | 9.75 vs 9.42 |
| `intake_gate` | 120 | 48/51/21 | 7.15 vs 7.42 | 49/51/20 | 7.97 vs 8.03 |
| `process` | 30 | 11/18/1 | 6.33 vs 6.9 | 20/10/0 | 7.63 vs 7.0 |
| `recommend` | 30 | 19/11/0 | 7.03 vs 6.87 | 18/12/0 | 8.1 vs 7.7 |
| `relations_messages` | 150 | 56/63/31 | 7.13 vs 7.27 | 53/65/32 | 7.84 vs 7.92 |
| `reports` | 120 | 60/50/10 | 7.33 vs 7.2 | 62/47/11 | 8.04 vs 7.91 |
| `resolve` | 60 | 28/11/21 | 7.93 vs 7.68 | 25/15/20 | 8.62 vs 8.52 |

## Per-Function Results (All 38 Tasks)

| Function | Seat | Incumbent | N | Opus W/L/T | Opus Mean | Opus Inv | Neon W/L/T | Neon Mean | Neon Inv | JSON% (E/I) | p50s (E/I) | Verdict |
|---|---|---|---:|---|---:|---:|---|---:|---:|---|---|---|
| `flat_extract` | `flat` | `glm-5.3-flash` | 30 | 28/2/0 | 7.57 vs 4.97 | 1/9 | 30/0/0 | 8.43 vs 5.57 | 0/2 | 100.0/100.0 | 13.5s/6.8s | ADOPT EMBER |
| `function_assign_doc` | `flat` | `glm-5.3-flash` | 30 | 14/8/8 | 7.67 vs 7.17 | 0/2 | 13/7/10 | 8.57 vs 7.93 | 0/0 | 100.0/100.0 | 3.1s/1.5s | ADOPT EMBER |
| `function_assign_msg` | `relations_messages` | `gpt-6-luna` | 30 | 4/13/13 | 7.47 vs 8.07 | 0/0 | 3/12/15 | 8.47 vs 8.97 | 0/0 | 100.0/100.0 | 2.4s/2.1s | KEEP INCUMBENT |
| `source_date` | `flat` | `glm-5.3-flash` | 30 | 0/0/30 | 9.57 vs 9.57 | 0/0 | 0/0/30 | 10.0 vs 10.0 | 0/0 | 100.0/100.0 | 1.3s/1.0s | CANDIDATE / PARITY+ |
| `meeting_summary` | `flat` | `glm-5.3-flash` | 30 | 16/14/0 | 7.43 vs 7.23 | 17/24 | 16/13/1 | 8.1 vs 7.9 | 8/14 | n/a | 2.5s/2.5s | CANDIDATE / PARITY+ |
| `support_check` | `flat` | `glm-5.3-flash` | 30 | 0/1/29 | 9.07 vs 9.23 | 0/0 | 0/1/29 | 9.9 vs 10.0 | 0/0 | 100.0/100.0 | 2.4s/1.2s | PARITY / MIXED |
| `support_rewrite` | `flat` | `glm-5.3-flash` | 30 | 8/3/19 | 7.57 vs 6.97 | 2/4 | 7/4/19 | 9.47 vs 8.73 | 0/1 | 100.0/100.0 | 3.1s/1.6s | ADOPT EMBER |
| `relations_messages` | `relations_messages` | `gpt-6-luna` | 30 | 9/20/1 | 6.33 vs 7.0 | 7/13 | 10/19/1 | 7.07 vs 7.87 | 2/2 | 100.0/100.0 | 10.1s/29.0s | KEEP INCUMBENT |
| `relations_messages_audit` | `relations_messages` | `gpt-6-luna` | 30 | 12/17/1 | 6.8 vs 7.3 | 7/8 | 10/20/0 | 7.07 vs 7.8 | 6/7 | 100.0/100.0 | 9.9s/28.1s | KEEP INCUMBENT |
| `relations_messages_gate` | `relations_messages` | `gpt-6-luna` | 30 | 21/8/1 | 7.03 vs 6.17 | 1/4 | 18/10/2 | 7.53 vs 6.6 | 1/5 | 100.0/100.0 | 9.1s/16.9s | ADOPT EMBER |
| `decision_extract` | `relations_messages` | `gpt-6-luna` | 30 | 10/5/15 | 8.03 vs 7.8 | 1/5 | 12/4/14 | 9.07 vs 8.37 | 1/3 | 100.0/100.0 | 2.6s/4.6s | CANDIDATE / PARITY+ |
| `intake_gate` | `intake_gate` | `gpt-6-luna` | 30 | 9/8/13 | 8.17 vs 8.27 | 1/0 | 10/7/13 | 9.03 vs 8.87 | 1/0 | 100.0/100.0 | 2.8s/2.3s | PARITY / MIXED |
| `correction_triage` | `intake_gate` | `gpt-6-luna` | 30 | 17/11/2 | 7.0 vs 6.87 | 6/2 | 17/11/2 | 7.9 vs 7.4 | 2/1 | 100.0/100.0 | 3.4s/2.7s | KEEP INCUMBENT (invented facts) |
| `eval_draft` | `intake_gate` | `gpt-6-luna` | 30 | 9/17/4 | 7.67 vs 8.07 | 0/0 | 6/21/3 | 7.93 vs 8.9 | 0/0 | 100.0/100.0 | 2.2s/2.2s | KEEP INCUMBENT |
| `glossary_drift` | `intake_gate` | `gpt-6-luna` | 30 | 13/15/2 | 5.77 vs 6.47 | 7/15 | 16/12/2 | 7.0 vs 6.97 | 4/13 | 100.0/100.0 | 6.0s/9.5s | PARITY / MIXED |
| `resolve_judge` | `resolve` | `gpt-6-luna` | 30 | 7/3/20 | 8.13 vs 8.5 | 2/0 | 5/5/20 | 9.07 vs 9.47 | 2/0 | 100.0/100.0 | 1.9s/2.3s | KEEP INCUMBENT |
| `entity_describe` | `resolve` | `gpt-6-luna` | 30 | 21/8/1 | 7.73 vs 6.87 | 5/5 | 20/10/0 | 8.17 vs 7.57 | 2/1 | 100.0/100.0 | 3.0s/3.5s | ADOPT EMBER |
| `contradiction_compare` | `contradictions` | `gpt-6-luna` | 30 | 16/7/7 | 7.7 vs 7.37 | 1/3 | 13/11/6 | 8.57 vs 8.43 | 0/1 | 100.0/100.0 | 2.4s/2.4s | CANDIDATE / PARITY+ |
| `process_pass` | `process` | `gpt-6-luna` | 30 | 11/18/1 | 6.33 vs 6.9 | 32/5 | 20/10/0 | 7.63 vs 7.0 | 9/1 | 100.0/100.0 | 4.7s/9.4s | KEEP INCUMBENT (invented facts) |
| `community_report` | `reports` | `gpt-6-luna` | 30 | 13/17/0 | 6.27 vs 6.57 | 45/16 | 11/18/1 | 7.0 vs 7.43 | 23/7 | 100.0/100.0 | 6.7s/14.0s | KEEP INCUMBENT (invented facts) |
| `context_summary` | `reports` | `gpt-6-luna` | 30 | 28/1/1 | 8.13 vs 6.77 | 9/26 | 18/11/1 | 8.2 vs 7.83 | 5/9 | 100.0/100.0 | 4.8s/9.5s | ADOPT EMBER |
| `knowledge_check` | `reports` | `gpt-6-luna` | 30 | 6/22/2 | 6.7 vs 7.33 | 0/1 | 11/12/7 | 8.1 vs 8.17 | 0/0 | 100.0/100.0 | 4.4s/8.2s | KEEP INCUMBENT |
| `proactive_summary` | `reports` | `gpt-6-luna` | 30 | 13/10/7 | 8.23 vs 8.13 | 0/0 | 22/6/2 | 8.87 vs 8.2 | 0/0 | 100.0/100.0 | 2.2s/2.3s | CANDIDATE / PARITY+ |
| `recommend` | `recommend` | `gpt-6-luna` | 30 | 19/11/0 | 7.03 vs 6.87 | 10/1 | 18/12/0 | 8.1 vs 7.7 | 0/1 | 100.0/100.0 | 7.3s/13.2s | KEEP INCUMBENT (invented facts) |
| `eval_grade` | `grade` | `gpt-6-luna` | 30 | 5/2/23 | 8.53 vs 8.3 | 2/0 | 3/4/23 | 9.33 vs 9.57 | 0/0 | 100.0/100.0 | 3.7s/3.5s | SPLIT / MIXED |
| `decline_check` | `grade` | `gpt-6-luna` | 30 | 4/1/25 | 8.6 vs 7.7 | 0/0 | 4/1/25 | 9.47 vs 8.63 | 0/0 | 100.0/100.0 | 1.8s/2.9s | ADOPT EMBER |
| `intent_check` | `grade` | `gpt-6-luna` | 30 | 0/0/30 | 9.93 vs 9.93 | 0/0 | 0/0/30 | 10.0 vs 10.0 | 0/0 | 100.0/100.0 | 1.8s/1.4s | CANDIDATE / PARITY+ |
| `reply_match` | `grade` | `gpt-6-luna` | 30 | 2/2/26 | 8.9 vs 8.9 | 0/0 | 4/0/26 | 9.93 vs 9.13 | 0/0 | 100.0/100.0 | 1.4s/2.1s | CANDIDATE / PARITY+ |
| `profile_check` | `grade` | `gpt-6-luna` | 30 | 1/0/29 | 9.73 vs 9.57 | 0/0 | 1/0/29 | 10.0 vs 9.77 | 0/0 | 100.0/100.0 | 1.2s/1.3s | CANDIDATE / PARITY+ |
| `profile_split` | `answer` | `claude-haiku-5.5` | 30 | 11/1/18 | 9.33 vs 8.73 | 0/0 | 12/0/18 | 9.97 vs 9.07 | 0/0 | 100.0/100.0 | 1.3s/1.0s | ADOPT EMBER |
| `answer_local` | `answer` | `claude-haiku-5.5` | 30 | 13/17/0 | 6.67 vs 7.07 | 6/14 | 12/18/0 | 7.17 vs 7.53 | 2/10 | 100.0/96.7 | 5.2s/16.7s | KEEP INCUMBENT |
| `answer_map` | `answer` | `claude-haiku-5.5` | 30 | 13/15/2 | 6.67 vs 6.9 | 8/21 | 22/6/2 | 8.03 vs 6.7 | 0/5 | 100.0/100.0 | 5.9s/12.4s | SPLIT / MIXED |
| `answer_global` | `answer` | `claude-haiku-5.5` | 30 | 20/10/0 | 7.23 vs 6.13 | 18/25 | 23/7/0 | 8.0 vs 6.13 | 3/16 | 100.0/96.7 | 6.1s/13.0s | ADOPT EMBER |
| `interview_followup` | `answer` | `claude-haiku-5.5` | 30 | 20/9/1 | 7.63 vs 6.43 | 0/5 | 18/11/1 | 8.13 vs 7.3 | 0/4 | n/a | 2.5s/2.1s | ADOPT EMBER |
| `reply_check` | `answer` | `claude-haiku-5.5` | 30 | 1/2/27 | 8.83 vs 8.9 | 0/0 | 1/2/27 | 9.57 vs 9.73 | 0/0 | 100.0/100.0 | 1.4s/0.7s | PARITY / MIXED |
| `translate_question` | `answer` | `claude-haiku-5.5` | 30 | 21/9/0 | 8.33 vs 7.33 | 0/3 | 21/7/2 | 8.83 vs 7.77 | 0/0 | n/a | 3.9s/0.7s | ADOPT EMBER |
| `interview_converse` | `converse` | `claude-haiku-5.5` | 30 | 15/9/6 | 7.77 vs 7.27 | 0/5 | 18/8/4 | 8.63 vs 8.07 | 0/1 | 100.0/100.0 | 2.0s/2.4s | ADOPT EMBER |
| `interview_clarify` | `converse` | `claude-haiku-5.5` | 30 | 11/19/0 | 5.93 vs 6.7 | 22/14 | 15/15/0 | 7.37 vs 7.23 | 4/0 | 100.0/100.0 | 3.9s/4.5s | KEEP INCUMBENT (invented facts) |

## Engineering & Production Notes

1. **Reasoning-effort requirement on Meta direct API**: `muse-ember-1.1` defaults to `reasoning_effort="max"` (timing out >30 s on short prompts) when omitted. In `apps/brain/brain/llm.py`, `_META_ALLOWED_PARAMS` currently drops `reasoning_effort`, so `reasoning_effort` must be allowlisted for Meta before adopting any `meta-model-api/muse-ember-1.1` seat.
2. **Meta API key & reliability**: The production Meta key returned HTTP 401 that day; POP's active Meta key completed **1,140/1,140 calls with 0 errors and 100.0% valid JSON** at 14 concurrent (150 RPM / 3M TPM quota).
3. **OpenRouter**: `meta/muse-ember-1.1:free` is currently excluded by workspace guardrails (HTTP 404).
4. **Latency & token profile**: At `reasoning_effort="low"`, Muse Ember 1.1 is **2–3× faster** than Luna on heavy stages (`relations_messages` 10.1 s vs 29.0 s, `community_report` 6.7 s vs 14.0 s, `process_pass` 4.7 s vs 9.4 s) and **2–3× faster** than Haiku on answer stages (`answer_local` 5.2 s vs 16.7 s, `answer_global` 6.1 s vs 13.0 s). Against GLM-5.3-Flash on `flat_extract`, Ember is slower (13.5 s vs 6.8 s median) because it spends ~3.4k hidden reasoning tokens, while delivering massive quality and reliability gains.
