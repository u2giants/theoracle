---
summary: "Handoff registering the open implementation plan for the five live Oracle v4 prompt, thinking-truncation, and routing bugs."
kind: living
status: open
read-when: "picking up plan_oracle_v4_live_prompt_and_routing_bugs.md to fix the five live prompt and routing bugs in Oracle v4"
---

# Handoff — Oracle v4 Five Live Prompt & Routing Bugs Plan

- **Created (EST):** 2027-01-01 4:20 PM EST
- **Status:** Open — implementation plan written, audited, and committed; implementation not yet started.
- **Owning plan:** [`plan_oracle_v4_live_prompt_and_routing_bugs.md`](../plan_oracle_v4_live_prompt_and_routing_bugs.md)
- **Triggering bake-off record:** [`evals/bakeoffs/2027-01-01-oracle-v4-caching-and-session-persistence.md`](../evals/bakeoffs/2027-01-01-oracle-v4-caching-and-session-persistence.md) (PR `#3431`)
- **Base `main` verified at:** `84e7f233`

## What is done

- Documented Albert's 2027-01-01 working-first owner ruling (`docs/owner-rulings.md`, `AGENTS.md`).
- Completed 8-subagent Codex (`gpt-6.2-sol`, `medium`) bake-off swarm across all 15 Oracle v4 AI seats plus the Teams interview bot and archived all evidence (`Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-caching-and-session-persistence-swarm.zip`, SHA-256 `d675259f45e6b50f`).
- Verified current state of all five discovered bugs against `origin/main` (`84e7f233`):
  - Bug 1 (`ops_answer` 192-token thinking truncation + Decision-model fallback): **unfixed**.
  - Bug 2 (`ops_extract` schema): **partially fixed** (`f456e058` appended schema in `__main__.py`; `observation_read.md` still needs 0-based index & enum alignment).
  - Bug 3 (`ops_blind_verify` Decision-model HTTP 400 + missing `BlindDecision` schema): **unfixed**.
  - Bug 4 (`ops_embed` Perplexity `input_type="query"`): **core fixed** (`a9318ad9`); regression test & no-cross-model-fallback guard remain.
  - Bug 5 (`interview_clarify` 300-token thinking truncation + POP approval terminology): **unfixed**.
- Authored and self-audited [`plan_oracle_v4_live_prompt_and_routing_bugs.md`](../plan_oracle_v4_live_prompt_and_routing_bugs.md) with all 13 sections, adversarial-cases table, `lead-only`/`helper-ok` splits, and lead launch prompt.

## Next session starts here

Open [`plan_oracle_v4_live_prompt_and_routing_bugs.md`](../plan_oracle_v4_live_prompt_and_routing_bugs.md) (STATUS table first) and execute Steps 1–7 using the fenced Lead Launch Prompt at the bottom of that file. Retire this handoff file in the commit that finishes Step 7 (`AGENTS.md` §3a).
