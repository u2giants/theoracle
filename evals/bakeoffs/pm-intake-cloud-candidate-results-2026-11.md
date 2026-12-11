---
summary: "November 2026 cloud-candidate results for message intake relations and function assignment: zero-shot L8 candidates vs the correctness gate, and ScaleDown classify vs gpt-6-luna cost and accuracy."
kind: archive
status: done
read-when: a plan or handoff cites why cheap cloud routes failed the Step 2.3 gate, or why message function assignment routes to gpt-6-luna
---

# Cloud candidate results for message intake (2026-11)

Source: moved from plan_pm_message_intake.md on 2026-12-11 (drift entries 2026-11-21 and 2026-11-22)
Source: moved from plan_colab_gpu_offload.md on 2026-12-11

## Zero-shot relations candidates (2026-11-20 to 2026-11-21)

Every initial single-pass low-cost cloud API route failed the Step 2.3 correctness gate (`≥95%` one-sided 95% lower confidence bound). Synchronous runs peaked at `65.79%` point estimate (`57.07%` lower bound). Reconciled native/router batch upper bounds peaked at `93.28%–94.83%` even under optimistic unreviewed assumptions. One route missed the `≥98%` quote lower bound (`96.24%` / `97.28%`).

Step 2.3 exhausted all four zero-shot L8 candidates, provider batch routes, all four registered call-shape variants (`a`–`d`), and L8 failure-only fallbacks under the pinned `prompts/relations.md` prompt. The primary failure mode is scope/type overstatement (`39.1%` narrowed in step 2.1 gold) rather than quote matching. `Luna batch → Haiku batch` reaches `100%` quote validation at `$0.571/1,000` but `92.61%` best-case correctness LB.

Detail: [2026-11-20-pm-intake-relations.md](pm-intake-2026-11/2026-11-20-pm-intake-relations.md) and [2026-11-21-pm-intake-step-2-3-qualification.md](pm-intake-2026-11/2026-11-21-pm-intake-step-2-3-qualification.md).

## Message function assignment (2026-11-22)

Standalone ScaleDown `/classify` missed Step 2.5's held-out gates (`23.88%` wrong picks). Message `function_assign` cost, `gpt-6-luna` vs the prior GLM route: `$0.1704/1k` sync and `$0.0852/1k` batch vs `$0.1966/1k`; `0.7163` on the 15-question `brain/eval`.
