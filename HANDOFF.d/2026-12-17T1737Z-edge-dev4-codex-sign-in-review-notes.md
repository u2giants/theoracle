---
summary: "Oracle's live Google sign-in redirect passed. Two advisory edge cases remain tracked in #1838."
kind: handoff
status: OPEN
read-when: "Continuing Oracle sign-in review notes or checking why the original release stalled."
issue: 1838
owner: codex/oracle-sign-in-wrap-up
---

# Oracle sign-in review notes

## 0. Business decisions

None. Albert asked Oracle to return employees to the page they originally opened and authorized a live sign-in using his existing Google browser session. The original request is verified and closed.

## 1. Application

Oracle is POP's Company Map. Its web app sends signed-out visitors to sign-in before loading protected pages. The application checks employee eligibility separately from the sign-in destination.

## 2. Goal

Keep the requested internal page and query through Microsoft, Google, and email sign-in. This handoff preserves two narrower cases already tracked as advisory in [issue #1838](https://github.com/u2giants/theoracle/issues/1838).

## 3. Verified state and agent outcomes

- [PR #1837](https://github.com/u2giants/theoracle/pull/1837) landed the redirect fix. [PR #1839](https://github.com/u2giants/theoracle/pull/1839) fixed the blocking typecheck finding. [The recovery release](https://github.com/u2giants/theoracle/commit/f43937dbb8eb8c5fc3899b57b0b3de1d986c7ac1) passed the [live version check](https://github.com/u2giants/theoracle/actions/runs/50103201907).
- [Issue #1836](https://github.com/u2giants/theoracle/issues/1836) is closed with live proof. A signed-out visit to **Ask the Company Map** kept two query values after actual Google sign-in, and the protected heading rendered. All three sign-in methods passed the complete local flow against a simulated provider.
- GitHub diagnosis agent confirmed the source ref moved without a recorded merge or release event. Its sign-in follow-up found the old test-account record was unavailable. Albert's existing browser session supplied the live proof instead.
- Hosting diagnosis agent verified the old live version and the absence of a build for the first merge. The subsequent normal merge launched the verified release.
- Follow-up publishing agent opened and marked #1839 ready. The lead merged and verified it. All agents finished. There were no shared database edits, claims, or preview changes.

## 4. Failed approaches

The first checked merge returned a GitHub server error, although the tested source reached the remote main branch. GitHub initially showed #1837 open and Vercel received no production deployment. Retrying the merge did not create a release. The later, genuine typecheck correction merged normally and produced the production event. Both PRs now show merged. No manual production publish was used.

## 5. Findings

The login flow passes the protected path and query to the authentication callback. The callback validates the internal destination and still checks employee approval. A URL fragment is withheld from the server by the browser, so the local helper's fragment test did not prove end-to-end anchor preservation. An already-signed-in visit to the login page can also take the default path when another tab completed sign-in.

## 6. Exact next step

When continuing [#1838](https://github.com/u2giants/theoracle/issues/1838), start from the current main branch. Reproduce an anchor on a protected page and an original tab that reaches the login page after Google sign-in completed in a separate tab. Inspect the [home page](https://github.com/u2giants/theoracle/blob/main/apps/web/app/page.tsx), [login form](https://github.com/u2giants/theoracle/blob/main/apps/web/app/_components/login-form.tsx), and [return-path checks](https://github.com/u2giants/theoracle/blob/main/apps/web/lib/sign-in-return.test.ts). If the notes reproduce, fix each narrowly and verify the final address in both browser journeys, plus default sign-in and rejection of unsafe destinations. Leave production or permissions changes out of the follow-up.

## 7. Constraints

Use the [normal release path](https://github.com/u2giants/theoracle/blob/main/docs/agents/13-deployment.md). Keep the existing authorization checks. Live verification uses the public Oracle domain and an authorized browser sign-in. Because the original issue is closed, use #1838 for the two narrower findings.

## 8. Access and environment

Use an isolated current-main checkout and ordinary Oracle browser sign-in. The prior browser authorization applied to this session. Verify current permission and account availability before any new live test. No credentials are stored in this handoff.

## 9. Open risks

The two advisory cases have not been independently reproduced in a full browser journey. The deployed Google proof covers a protected page and query values. Recheck current source and the live release before using any recorded release as current state.
