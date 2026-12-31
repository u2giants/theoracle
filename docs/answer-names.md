---
summary: "When an Oracle answer names the colleague who said or decided something, and when the name is left out."
kind: living
status: current
read-when: changing whose name an answer shows, the answer prompts' line on names, or the blame check
---

# Names of colleagues in answers

## The rule

Albert, December 31, 2026, 12:13 PM EST, on "May an Oracle answer say which colleague said or decided something at
work?" (Q246): **"yes, as long is it's not a comment that blames someone else for something. if so, the sayer's name has to
be stripped."**

- **Named:** who said or decided something about the work, a manager or not.
- **Not named:** the person who says something that blames somebody else.
- **How we read it, not his words:** a complaint about a person, team or company counts as blame. In doubt the name is left out.
  Somebody who owns up to a mistake of their own blames nobody else, so the name may stay. The ruling is about the one who
  speaks, not about the one who is blamed. A correction to a sample or drawing that faults nobody is work, not blame.
- **Unchanged:** private matters stay out of answers, and no user sees single emails or chats
  (`apps/brain/brain/mail_privacy.py`).

## How it works

1. **The writer** (`answer_local.md`, `answer_global.md`) is told to name who said or decided something, to write "reported by"
   when somebody only passes it on, and to name nobody for blame or when it cannot tell.
2. **The decider** stored with a decision is shown to the writer as "recorded as decided by". It was wrong for 15 of 83 in a
   blind grade, so a name in the quote itself comes first. The sender of a quote is often not the one who decided.
3. **The check** (`apps/brain/brain/answer/names.py`) runs on the finished answer, whatever the writer did. A decision model gets
   each sentence that names a colleague, or whose sources do, with its quotes, and is asked once per person: does this
   person blame somebody here? The test and the cutoff are in
   [the test record](../evals/bakeoffs/2026-12-31-who-blames.md).
   All questions of one answer together get 12 seconds; the log line "names in the answer" gives the real time.
4. **Yes, unsure or no reply in that time:** that name becomes "a colleague" in the whole answer, its open points and its sources.
5. **When the question names the person,** "a colleague" would hide nobody. Only that
   sentence is left out; the rest may keep the name. The answer says that a detail was left out, but not why, because the reason
   would tell who blamed somebody.

Known names are everybody in Oracle's staff list, also those who left, and whoever speaks in a cited passage. So a person at a
factory, or a short name, is checked too when the passage shows them as the speaker.
