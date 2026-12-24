---
summary: "Owner-approved widening of mailbox and chat reading to staff who move an item from idea to customer (#768). Counts only."
kind: proof
status: done
read-when: "checking which departments mail and chat intake covers, and on whose approval"
---

# Idea-to-customer mailbox widening (#768)

Owner approval: Albert, 2026-12-02 ~2:21 PM EST — "yes, go ahead" to reading the
mailboxes and chats of the staff who move an item from idea to customer.

Counts only. No names, emails or message content.

## Who was added

Picked from the DesignFlow directory sync (`public.employees.department` /
`departments`): active staff in Design, Licensing, Production, Logistics
(shipping) and Sourcing (sampling).

- Matching active staff: 26
- Already monitored before this change: 3
- Added now: 23 (all on the company mail domain), all via the admin route
  `PUT /intake/roster/{id}` — 23 of 23 returned 200
- Each new person got one 90-day backfill job queued automatically

## Switch-on timing

Turned on at about 2:22 PM EST after the #801 retry-failed fix was confirmed live
(release slot released 1:41 PM EST, #768).

## Flow proof

Checked 11:32 PM EST, 2026-12-02 (counts only).

- Collection: all 23 new people collected at least once; about 19,300 email
  items and 12,000 Teams chat items collected since switch-on.
- Into the library (`cmap.source`): 1,784 email threads and 99 Teams chat
  threads created from the widened intake.
- Being read: in the 10 minutes before the check, 451 reading jobs finished.
  Of the new threads, 133 email and 6 Teams are fully read, 48 are mid-read,
  1,696 are still waiting in line.
- Spending cap `BRAIN_INTAKE_MAX_USD` unchanged.

## Fixes needed on the way (all live)

- Reading was stuck behind long single jobs. PR 900 added 3 reader helpers,
  and PR 903 keeps one of them for new sources only.
- The brain could not restart (9:22–9:50 PM EST): a startup check rejected the
  new "skipped" read state. Fixed by PR 902.
