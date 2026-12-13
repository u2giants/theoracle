# Owner rulings — theoracle

Dated decisions by Albert (owner). Newest first. Quote his exact words.

## 2026-12-13 ~12:00 AM EST — users never see mailboxes or individual emails (#768 B1)

Albert's exact words: "users should not see mailboxes or individual emails. they're supposed to be able to interact with the 'Brain' of the system."

Applied in B1:

- No user role reads raw mailboxes, message bodies or individual emails through any screen, API, MCP tool, shared report or source link. The brain API removes raw email fields from every JSON response (`apps/brain/brain/mail_privacy.py`).
- The Brain may still use mail company-wide for analysis. Users get the Brain's answers, citing email as non-raw references: system, date and what the email established.
- Only the service, for the Brain, and the independent auditor, through its private evidence path, touch originals.
- Mailbox copies decide only whether the Brain may still use a message: losing a copy, erasure, stale data during an outage, and loss of access.
