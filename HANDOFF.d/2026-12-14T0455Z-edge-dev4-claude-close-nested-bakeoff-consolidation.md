---
summary: "Close-nested handoff: bake-off results consolidated across POP repos; one task left (popcrm-web sweep)."
kind: handoff
status: open
read-when: continuing the bake-off consolidation, or sweeping popcrm-web
---

# Close-nested handoff — bake-off consolidation (2026-12-13)

## 1. Goal

Albert asked (2026-12-11): use `liquid/d1.3-ultra` to find every bake-off run or result in each repo's documentation, move it into that repo's designated bake-off folder, and leave a pointer wherever bake-offs are mentioned. Then: "do the same in the other repos … spin up a subsession for designflow plm and CRM".

## 2. Tree closed

| Session | Final state | Branch |
|---|---|---|
| Coordinator (this, theoracle) | closed | `docs/bakeoff-consolidation` merged and deleted |
| bakeoff-ai-devops | closed by its own wrap-up | all branches merged |
| bakeoff-popdam | closed by its own wrap-up | merged |
| bakeoff-shared-db | closed; no open tasks | merged |
| bakeoff-dflow | closed by its own wrap-up | merged into develop and sandbox-albert |

## 3. Landed (verified MERGED on GitHub 2026-12-13)

- theoracle: https://github.com/u2giants/theoracle/pull/1357 (`evals/bakeoffs/` + `README.md` register)
- ai-devops: https://github.com/popcre/ai-devops/pull/3447, https://github.com/popcre/ai-devops/pull/3449 (`docs/bake-offs/`)
- shared-db: https://github.com/popcre/shared-db/pull/7638
- popdam3: https://github.com/u2giants/popdam3/pull/1966 (`docs/bake-offs/`)
- designflow-backend: https://github.com/popcre/designflow-backend/pull/812
- designflow-item-master: https://github.com/popcre/designflow-item-master/pull/406
- The other four DesignFlow repos had no bake-off results.
- Side work the children did, also merged: the ai-devops GitHub-signature fix and tooling (3458, 3463, 3473, 3475, 3478, 3479, 3487, 3500). The GLM sign-in on hetz was approved by Albert and verified.

## 4. Method (repeat exactly)

1. Sweep script: copy the logic below (the original scratch copy may be gone). Split every `*.md` into heading sections. Keep the sections that match bake-off/compare/score keywords. POST each one to `https://openrouter.ai/api/alpha/decisions` with model `liquid/d1.3-ultra` and one choice question: `bakeoff_results` / `mention_only` / `unrelated`. The key is in 1Password at `op://vibe_coding/62ieeyycs4ierflalbbbt5pq5i/OPENROUTER_API_KEY`; inject it with the 1Password `op_run` tool, never in chat.
2. Read every `bakeoff_results` hit with p > 0.8 yourself; the classifier over-flags.
3. Whole bake-off documents: `git mv` them into the bake-off folder and fix every reference, including test fixture paths. Results embedded in living docs: cut them into a new record with "Source: moved from …", and leave one sentence plus a link. HANDOFF files: path fixes only.
4. Keep the bake-off folder's README index current and linked from AGENTS. Check every relative link. Docs-only: merge it yourself.

## 5. Open tasks

### 5.1 popcrm-web bake-off sweep

- **Goal:** the same consolidation in https://github.com/u2giants/popcrm-web (local `D:\repos\popcrm`, 15 markdown files mention bake-offs).
- **State:** not started. Claude Desktop needs the folder trusted before a session can start there; the trust prompt was declined once and later left unanswered.
- **Next action:** once Albert has trusted the folder, start a session there and apply §4.
- **Done when:** a merged PR moves the bake-off results into the repo's bake-off folder, with pointers left behind and every link resolving, or a verified report that there were no results.
- **Resume branch:** fresh from main.
- **Blocker:** folder trust in Claude Desktop (Albert's click).

## 6. Child handoffs

None written: every child closed with no open tasks.
