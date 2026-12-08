---
issue: 768
status: OPEN
owner: claude/subq-free-week-expiry-handoff
---

# Oracle: retire the SubQ Savant free-week rule after Sunday 2026-12-13

Written 2026-12-08 1:35 PM EST by the "Oracle: SubQ bake-off rerun" session on edge-dev4. The session is closing. The one piece of work left is dated: on or after Monday 2026-12-14, remove an owner rule that expires on its own.

## 0. Owner decisions (Albert only)

None pending. Settled; do not re-ask:
- 2026-12-07 11:00 PM EST, Albert: "Subq savant is free until the coming Sunday. Make rule for all sessions running in this repo to use it as much as you possibly can until Sunday. All they ask is that you give detailed feedback as to where it fell short for us and how they can improve it".
- 2026-12-08 7:40 AM EST, Albert: "don't keep subq savant just because its free. only keep it if it truly outperforms".
- 2026-12-08 11:57 AM EST, Albert, on the feedback list to SubQ: "i sent it already".

## 1. What this application is

The Oracle (`u2giants/theoracle`) reads POP Creations' documents, email, Teams chats and ClickUp activity, and builds a company knowledge map. The Python "brain" service runs batch model stages. The extraction stage is called `flat`.

## 2. What we set out to do, and why

- Rerun the SubQ (api.subq.ai) model bake-off on umbrella issue #768.
- Adopt SubQ Savant for extraction at the owner's request.
- Write the free-week rule.
- Recheck the adoption when Albert asked that Savant be kept only if it truly outperforms.

## 3. Current state — true at 1:35 PM EST 2026-12-08

- No production stage uses Savant. The extraction seat (`cmap.model_seat` row `stage='flat'`) is `z-ai/glm-5.3-flash` again since 8:42 AM EST. That was proven live: 1,774 extractions by glm-5.3-flash after the switch, and none by SubQ.
- The full result is in https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/subq-2026-12.md (section "Flat recheck 2026-12-08"). The live receipt is https://github.com/u2giants/theoracle/issues/768#issuecomment-7519135457.
- The free-week rule is live until Sunday 2026-12-13 11:59 PM EST:
  - the paragraph "SubQ Savant free week" near the top of https://github.com/u2giants/theoracle/blob/main/AGENTS.md;
  - the guide https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/subq-free-week.md (rules, how to call it, and the feedback log).
- The brain keeps SubQ routing code, which is harmless when unused. It lives in https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/llm.py: `subq/` model prefix, an 8-call gate, 429 backoff, and no temperature sent. The helper https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/subq/ask.py stays for future evals.
- **Found during wrap-up, not handled here:** at 1:33 PM EST the production Oracle database refused connections through the session pooler (`econnrefused`). `https://oracle-brain.designflow.app/health` returned `{"ok": false, "db": false}`. The coordinator session "Edge-dev3 to edge-dev4 handoff" was alerted. This handoff does not own that outage.

## 4. What did NOT work

- At `reasoning_effort: low` with `max_tokens: 8000`, Savant returned empty content on 26 of 40 extraction prompts: it spent all its tokens on hidden reasoning. It needs 16000 tokens or more.
- Savant rejects any `temperature` other than 1 (HTTP 400). The first production switch failed on 208 passages for that reason; fixed in #1021.
- SubQ allows only 10 Savant calls at once per company, and 429 replies carry no `Retry-After` header.

## 5. Key findings

- Quality on extraction: three blind graders over 38 pairs. gpt-6-luna favoured Savant (27/11). Claude Haiku (18/15/5) and Claude Sonnet (16/17/5) scored a tie.
- Speed: median 121 s per passage for Savant vs 6 s for glm-5.3-flash. Across all ten stages in the 2026-12-07 bake-off, quality was at parity, with more invented facts in reports and process maps.

## 6. Exact next steps (on or after Monday 2026-12-14)

1. Branch from `main`, for example `claude/subq-free-week-retire`.
2. In `AGENTS.md`, delete the whole "SubQ Savant free week" paragraph. Keep the rest of that section unchanged.
3. In `evals/bakeoffs/subq-free-week.md`, set front matter `status: archived` and make the summary say the rule expired 2026-12-13. Do not delete the feedback log.
4. Regenerate the docs index: `ai-doc-health --repo . --fix-index` from `popcre/ai-devops` `bin/`.
5. Open a PR, merge it, and delete this handoff file in the same PR.
6. Do not remove the brain's SubQ routing code; it costs nothing unused.
7. Unless Albert has said otherwise, close nothing on #768, which is the umbrella.

Done when: `main`'s AGENTS.md no longer mentions the free week, and this file is gone.

## 7. Constraints and gotchas

- Albert's replies: 120 words max, plain words, times in EST.
- Never change the OpenRouter guardrail.
- The SubQ key lives in 1Password `vibe_coding`, item `subq api key for subq.ai SubQ Snap and SubQ Savant`. Use the item id in `op://` references: the title has characters `op` rejects.

## 8. Access and environment

Plain docs work: git and `gh` on `u2giants/theoracle`. No database or production access is needed.

## 9. Open questions and risks

- If Albert extends the free week, change the dates instead of deleting.
- If SubQ ships a faster or better model, any new production use needs a fresh blind A/B that clearly wins, under the 2026-12-08 owner rule.
