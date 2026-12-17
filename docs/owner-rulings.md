# Owner rulings — theoracle

Dated decisions by Albert (owner). Newest first. Quote his exact words.

## 2026-12-17 ~10:36 AM EST — core intent: understand, learn, least human work (#768)

Trigger: the A2 question list asked staff to sort 306 questions, with a menu to fix a wrong department. Albert rejected the list.

Albert's exact words: "just telling you what department it goes into treats the symptoms, not the root cause. you need to look at the bigger picture the grand intent. I want to give as little work to humans as possible. you're not looking to learn from your mistakes to apply the fix at the root, otherwise you would have added a 'why?' text box. this needs to be ingrained into the root of the system. you and every future ai session need to understand this as the core intent of everything we're doing."

"to minimize work for humans you need to *understand* what's going on in the email, not just rigidly try to make rules to process the emails. in this case, who is asking the question and for their job why do they need this information. who are they asking it to and why does that person have the needed information."

Applied: `AGENTS.md` §0; step R1 in `plan_oracle_evidence_refactor.md`; the 306-question list is withdrawn.

## 2026-12-13 ~12:00 AM EST — users never see mailboxes or individual emails (#768 B1)

Albert's exact words: "users should not see mailboxes or individual emails. they're supposed to be able to interact with the 'Brain' of the system."

Applied in B1:

- No user role reads raw mailboxes, message bodies or individual emails through any screen, API, MCP tool, shared report or source link. The brain API removes raw email fields from every JSON response (`apps/brain/brain/mail_privacy.py`).
- The Brain may still use mail company-wide for analysis. Users get the Brain's answers, citing email as non-raw references: system, date and what the email established.
- Only the service, for the Brain, and the independent auditor, through its private evidence path, touch originals.
- Mailbox copies decide only whether the Brain may still use a message: losing a copy, erasure, stale data during an outage, and loss of access.
