---
summary: "Oracle sends sign-in email again. One full email sign-in, an invitation test and an unmerged Sign out button are parked at the bottom of the list."
kind: handoff
status: OPEN
read-when: "Finishing issue 981, testing Oracle email sign-in or invitations, or adding a Sign out button to the Company Map."
issue: 981
owner: claude/981-handoff
---

# Oracle email sign-in: fixed for sending, final proof parked

## 0. Business decisions only the owner can make

None. Already settled, do not re-ask: on December 24, 2026 the owner put email sign-in last on the to-do list. Do not start this ahead of other work.

## 1. What this application is

Oracle is POP Creations' Company Map: a website where employees ask how the company works. The web app is Next.js on Vercel at https://oracle.designflow.app. Sign-in is handled by Supabase Auth. Employees can sign in with Microsoft, Google, or a link sent by email. Supabase sends that email through Brevo, an outside mail service.

## 2. What we set out to do, and why

[Issue 981](https://github.com/u2giants/theoracle/issues/981) reported that asking for a sign-in link returned HTTP 500 before any email was sent. The goal was to prove the cause, fix it, and see one real email sign-in succeed.

## 3. Current state

- **Fixed and live:** Supabase now holds a new Brevo SMTP key. A test sign-in email returned HTTP 200, and Brevo's log showed it delivered on December 24, 2026 at 1:42 PM EST. Only the SMTP password changed.
- **Merged:** mail settings and the 90-day key rule, [PR 2070](https://github.com/u2giants/theoracle/pull/2070), in [docs/configuration.md](https://github.com/u2giants/theoracle/blob/main/docs/configuration.md).
- **Not merged:** a Sign out button for the Company Map with a browser test, [PR 2078](https://github.com/u2giants/theoracle/pull/2078). It was closed when the work was parked. Its branch, [claude/map-sign-out](https://github.com/u2giants/theoracle/tree/claude/map-sign-out), is pushed and kept. Its test results were never confirmed, and the test was not run locally.
- **Not tested:** a person signing in with an emailed link, and an employee invitation from the admin page. Invitations use the same mail login ([_actions.ts](https://github.com/u2giants/theoracle/blob/main/apps/web/app/admin/employees/_actions.ts)).

## 4. What did not work

- **Reading the original failure's server log.** Supabase logs from December 4 had expired. A live attempt was needed to see the refusal.
- **Switching the old Brevo key back on.** It had been deactivated. After reactivation, three attempts over nine minutes still failed; the first two were confirmed as the same refusal. Oracle was probably holding a different password. The old key is off again.
- **Using the test email to prove sign-in.** It was requested outside the web page, so its link has no matching browser session and cannot complete the web sign-in.
- **Asking a signed-in person to test.** Oracle skips the sign-in page when a session exists, and the Company Map has no Sign out button.

## 5. Root causes and key findings

- The auth log showed `535 "5.7.8 Authentication failed"`: Brevo refused the mail login stored in Supabase.
- Brevo deactivates an SMTP key after 90 days without a successful send. The old key was last used on June 17, 2026, which fits, though Brevo did not state the reason.
- Oracle sends email in only two places: sign-in links and employee invitations.
- The only existing Sign out button is in the [admin layout](https://github.com/u2giants/theoracle/blob/main/apps/web/app/admin/layout.tsx).

## 6. Exact next steps

1. Reopen PR 2078, update its branch from main, and wait for every test, including the Company Map browser test. You'll know it worked when all checks pass and the button shows on https://oracle.designflow.app/map after merging.
2. Ask the owner to sign out, request an email link on the sign-in page, and open it in the same browser. You'll know it worked when they land on the Company Map and the Supabase auth log shows the login.
3. When an employee next needs inviting, check that the invitation is delivered. You'll know it worked when Brevo's log shows it delivered.
4. Close issue 981 with that proof and delete this file.

## 7. Constraints and gotchas

- Do not sign in as a person, open anyone's mailbox, or send test emails to staff.
- Web changes go live on merge. Never merge with a failing test.
- If the key goes 90 days without a send, Brevo will turn it off and the same error will return. The key also expires on December 24, 2027.
- Creating a Brevo key needs a code sent to the account owner's mailbox, so the owner must enter it.

## 8. Access and environment

- The key is in 1Password, vault `vibe_coding`, item "Brevo SMTP key - The Oracle sign-in email (production, Supabase Auth)".
- Supabase logs are readable through the Supabase connector for Oracle. The signed-in Supabase command-line tool can compare and update auth settings. Declare only the mail settings and preview first, so nothing else changes.

## 9. Open questions and risks

- Low email use could let the key lapse again. No reminder or automatic send exists.
- Main may have moved past PR 2078; check the Company Map menu before reopening it.
