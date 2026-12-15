# Handoff: blank ScaleDown/SubQ Coolify entries on oracle-brain (Blocked)

## 1. Goal
Delete four blank environment entries from the Coolify app `oracle-brain`. This is the last step of Albert's request "ScaleDown is an ai model and should be done from central_admin". The decision record is https://github.com/u2giants/theoracle/issues/1806.

## 2. Status (6:44 PM EST 2026-12-15)
- Done: confirmed Oracle no longer calls ScaleDown. PR #774 (commit 1da86e1c, 2026-12-01) replaced it with liquid/d1.3-ultra. No code in apps/, packages/ or trigger/ reads SCALEDOWN_API_KEY. Coordinator 4 (#768) decided not to bring ScaleDown back, so the central_admin provider, the sealed key and the live-proof steps were dropped. Evidence is on #1806.
- Blocked: the delete itself.

## 3. Exact targets
Coolify: https://coolify.designflow.app, application uuid `uge6pfm4qapktivto4981mtg` (oracle-brain). All four entries have an empty value (length 0):
- SCALEDOWN_API_KEY: prod `mylg9p3vtkxb91fwmswisnsc`, preview `p3x5t56o5tjgtdzpiqjkomf6`
- BRAIN_SUBQ_API_KEY: prod `y8tb6aqiov8zcmdcw2ykey4v`, preview `vsdwfdtt02aijsieopfxvsnp`

## 4. What was tried and failed
`DELETE /api/v1/applications/uge6pfm4qapktivto4981mtg/envs/<env_uuid>` returned HTTP 403 with both of these 1Password vibe_coding items:
- "Coolify API Token - Hetz production VPS"
- "Coolify API token - Oracle deploy - release sessions only (theoracle)"

Both tokens can read the env list. The other saved Coolify tokens are either read-only or scoped to other apps.

## 5. Missing permission
A Coolify API token with the `write` (or `root`) ability on the team that owns oracle-brain.

## 6. Next action
Once such a token exists in vibe_coding (stored by whoever owns Coolify token creation; never ask Albert to type one), run the four DELETEs through 1Password op_run with the token in an env reference. Then re-list `/envs` and confirm none of those keys remain.

## 7. Verify
Re-listing `/envs` shows neither SCALEDOWN_API_KEY nor BRAIN_SUBQ_API_KEY. Post the result on #1806 and close it.

## 8. Risk
Low. Brain sets env_ignore_empty, so blank entries have no effect. Deleting them needs no redeploy.

## 9. Retention
Delete this file once #1806 is closed with the re-list proof.
