---
summary: Dated owner rulings for The Oracle engineering and system intent.
kind: decision
status: current
read-when: Checking Oracle system intent, email privacy, or licensing judgment boundaries
---

# Owner rulings — theoracle

Dated decisions by Albert (owner). Newest first. Quote his exact words.

## 2027-01-01 ~4:12 PM EST — Gemini Decision 2 free AI Studio first, delete small-sample bake-offs, apply model changes & Astra tie-breaker

Albert's exact words, typed in chat:

"log these new results and delete the old results because they were wrong because they were based off of too-small a sample size. completely delete those records.
make sure our usage of google gemini decision 2 goes first through our free daily alotment with google ai studio and then falls back to openrouter.
make these model changes based on the new performance test.
i am non-technical and don't understand what you and glm disagreed on, but let /ask-codex gpt-6.3 astra light be the tie-breaker"

What this means:

- **Google AI Studio free allotment first for ALL `google/gemini-decision-2` calls:** `apps/brain/brain/decisions.py:post_decision` now tries `google_free.post` (Google AI Studio free 10,000 calls/day Pacific allotment, default ON when the `google-free` key exists in POP Admin) before falling back to OpenRouter `/api/alpha/decisions`.
- **Small-sample Stage 7B records deleted:** Removed the nine earlier 2026-12-31 and small-sample 2027-01-01 records from `evals/bakeoffs/` and `evals/bakeoffs/README.md`, keeping only the harder larger-sample records.
- **Model changes applied with GPT-6.3 Astra Low tie-breaker:** Switched POP Admin `ops_vision_diagram` (`anthropic-direct/claude-sonnet-5-6`), `ops_vision_standard` (`meta-direct/muse-ember-1.1`), `ops_eval_grade` (`nace/drex-max-v2.5`), fixed chat-path compatibility on `ops_credential_screen` and `ops_blind_verify` (`anthropic-direct/claude-haiku-5-5` primary until decision-model code paths exist), updated backups to `nace/drex-max-v2.5` and `subq-direct/subq-savant-1.5`, and per GPT-6.3 Astra Low held `ops_rerank` (`cohere/rerank-4-fast` / `amazon/rerank-v1`), `ops_answer` (`anthropic-direct/claude-haiku-5-5`), and `ops_extract` until code wiring and targeted real-data verification complete.

## 2027-01-01 ~2:39 PM EST — Get The Oracle 100% working first, then secure it

Albert's exact words, typed in chat:

"i don't care about privacy or data retention or anything like that right now. i have been working on The Oracle for 11 months now (you'll notice we are on v4 now. that's 4 full rebuilds) and have not gotten it working. we are going to first get it 100% working, and then figure out how to secure it. document that."

What this means:

- **Working first, hardening second:** priority right now is getting The Oracle 100% working accurately and reliably. Privacy, data-retention restrictions (such as zero-data-retention host pins or `store: false`), and security hardening must not block functionality, accuracy, caching, session persistence, or model/provider testing while getting the system working.
- **Re-securing happens after:** once The Oracle is verified 100% working, we return to design and apply the privacy, retention, and security controls.
- **Supersedes (temporarily until working):** the 2026-12-23 provider-retention restriction and privacy/retention blocks on model routing, prompt/context caching, and provider session persistence.

## 2027-01-01 ~2:18 PM EST — one-time Perplexity semantic re-embedding of 6-month Oracle history (Q51)

Albert's exact words, typed in chat:

"Spend ~$15 once for Perplexity semantic search on 6-month Oracle history"

What the answer means:

- **Q51, 6-month historical semantic search vectors.** Run a one-time deduplicated embedding backfill over the copied 6 months of eligible Oracle v4 operational history using POP Admin's configured `ops_embed` model (`perplexity/pplx-embed-v2-context-9b`), giving full semantic and English/Chinese retrieval across historical business rules, documents, attachments, Teams chats, ClickUp items, and emails without retroactively running LLM obligation extraction on historical email.

## 2027-01-01 ~10:56 AM EST — copy retained 6-month history into Oracle v4 and track new incoming messages (Q49)

Albert's exact words, typed in chat:

"Q49: Copy retained 6-month history into Oracle v4 and track new incoming messages"

What the answer means:

- **Q49, 6-month unstructured history bridge.** Copy the retained 6 months of eligible unstructured history (business rules, uploaded documents, OPS-14-passing attachments, spreadsheets, emails, Teams chats, and ClickUp messages) from Ashburn Postgres staging tables into Oracle v4's `ops` operational store at `$0` AI cost, preserving every privacy rule (`raw_display_allowed = false` on private channels, `allowed_employee_ids` on restricted docs, and multi-copy mailbox revocation).
- **Q49, forward-only obligation tracking.** Turn on forward-only triage and obligation tracking for newly arriving messages going forward without retroactively re-reading historical emails with AI.

## 2026-12-30 ~3:36 PM EST — a key for tests only, and a new test of the answer check (Q166, Q168)

Albert's exact words, typed in chat:

"Q166: A"
"Q168: i don't care about retention. test Drex, Ember and Savant on new checks for at most. then /bake-off-log report back to me with the results to see whether it becomes the backup and if it should be first."

What each answer means:

- **Q166, OpenRouter.** A was: "Yes. Create a key for tests only, with its own limit of $10 a day." Tests use that key, never Oracle's own. It is in 1Password as "OpenRouter API Key - The Oracle TESTS ONLY ($10 a day)".
- **Q168, the check of each answer sentence.** The amount was left out; choice A on the page said at most $1, so $1 was the ceiling. That Drex's supplier keeps text for 30 days does not block using it here. After [the results](../evals/bakeoffs/2026-12-30-answer-check-drex-savant.md) he answered at 4:10 PM EST: "Q168: A". A was: "Drex becomes the backup. Ember stays first. The AI makes the small change this needs in Oracle."

## 2026-12-30 ~2:41 PM EST — Gemini Decision 2 matches names (Q215)

Albert's exact words, typed in chat:

"if Fewer wrong joins matters more then we should be using gemini decision 2 and not deepseek, correct?"
"i don't care about retention"

What the answer means:

- **Q215 is A:** Gemini Decision 2 decides whether two names mean the same thing. It replaces his choice of DeepSeek 1214 (Q208), made before the test of the decision models.
- **Why:** a wrong join does more harm than a missed one. In [the first test](../evals/bakeoffs/2026-12-30-decision-models-matching.md) Gemini made 4 wrong joins and 24 misses in 476; DeepSeek made 23 and 3.
- **How sure:** 90%, with the shares of duplicate entries added together. The first test's 70% was our number, not Albert's, and made 8 wrong joins on 298 fresh names. The 90% way made 2 on 293 other names; DeepSeek made 18 ([record](../evals/bakeoffs/2026-12-30-gemini-fresh-names.md)).
- **Retention:** whether the host keeps the text does not decide the choice of this model.
- **Free channel accepted (~3:22 PM EST, relayed by the coordinating session):** "still use the free channel". He was first told that Google asks users of its free channel not to send confidential or personal information, and that people there may read the text. The first 10,000 matching calls of a Pacific day may use it ([#3071](https://github.com/u2giants/theoracle/issues/3071)).

## 2026-12-30 ~2:30 PM EST — who sees late-sample figures, and waste before a higher limit (Q169, Q170)

Albert's exact words, typed in chat:

"Q169: A"
"Q170: We first have to root out waste. i have a feeling we're sending garbage to the LLMs and burning money."

What each answer means:

- **Q169, late samples.** A was: "Every POP employee who can use Oracle." They get the causes and the figures per factory and Licensor in chat answers. The question promised, and it still holds: no staff member is named as the cause, no emails or mailboxes are shown, and factories and other outsiders never see it.
- **Q170, background reading on the Muse model through OpenRouter.** Not raised to $70 a day; it stays at $36. Finding what is sent to the AI models for nothing comes first (#3070). Ask about a higher limit only after that.

## 2026-12-30 ~12:55 PM EST — daily limit for all AI together (Q202)

Albert's exact words, typed in chat:

"Q202: A, but if it goes above that i don't want it to just stop and move to the next day, i want an analysis of what's going on that it wants to spend more than that."

What the answer means:

- **Q202, the amount.** A was: "$75 a day for everything together." It counts every AI supplier and every kind of Oracle work in one New York day.
- **Q202, above the amount.** Holding work until the next day is not enough. Oracle must give Albert an analysis: what spent the money, how that differs from an ordinary day, why more work wants to run, and what that work would cost.
- **Q202, not answered.** Whether extra work on old material waits while the analysis is made. New messages and staff questions were never meant to wait; the question said so.

## 2026-12-25 ~2:07 PM EST — older email files, guides, and what freelancers charge (Q151, Q155, Q157)

Albert's exact words, typed in chat:

"Q151: yes"
"Q157: B"
"Q155: A"

What each answer means:

- **Q151, files of older emails.** The question was whether Oracle may read files from emails between August 24 and November 23, 2026. "Yes" did not name one of the two yes-choices. The smaller, recommended one is applied: one month at a time, newest first. October 24 to November 23 is read with a stop at $25; Albert sees the true cost and what it added before the next month starts.
- **Q155, manuals and guides.** Oracle may read manuals, guides and written instructions from customers, licensors, carriers and testing companies that are attached to emails, recognized from the subject, the file name or the start of the file, also when the email's text does not mention them. Contracts stay out unless the email's text shows that they help. It extends Q66 and Q111. Company rule: [OPS-14](https://github.com/popcre/shared-db/blob/main/docs/business-rules/company-operations-and-systems-of-record.md#ops-14-which-email-attachments-oracle-may-read).
- **Q157, freelancers.** B was: "Everything a freelancer charges is private. Oracle uses only the project details, once the amounts can be cut out." It covers an hourly rate, a fixed monthly amount and a price per artwork or project, and a one-person company that carries its owner's name. Until the amounts can be cut out, the whole invoice stays out. It extends Q126. Not covered: a supplier or factory that is not one person.

## 2026-12-25 ~11:00 AM EST — delivery date by shipping term, and the sample factory (Q143, Q144, Q145)

Albert's exact words, typed in chat:

"Q143: A, but only if you have a secure way of getting these passwords to the applications and services that legitimately need them and don't break anything. and /secrets-to-1password"
"Q144: It depends on the shipping terms of the order. If the order is FOB, the delivery date is the handover in china. If the order is mDDP, the delivery date is the handover in china. if the order is POE, the delivery date is when the container is cleared, the invoices are paid, and the carriers have issued a Delivery ORder (D.O.). If the order terms are LDP/Warehouse, the delivery date is when the goods are available for pickup from our domestic warehouse (document this in /pop-business-rules and the repo knowledge base, and everywhere else relevant)"
"Q145: 'Sample Vendor' = Factory from albert. I (albert) choose this."

What each answer means for Oracle:

- **Q144.** The company rule is owned by [What counts as the delivery date](https://github.com/popcre/shared-db/blob/main/docs/business-rules/shipping-terms-and-delivery-responsibility.md#what-counts-as-the-delivery-date-by-sales-order-term). Oracle finds the sales-order term first, then compares that term's event with the cancel date. It never calls an order late, or on time, from the sailing date. Where the event has no recorded date, Oracle says the delivery date is not known.
- **Q144, not answered.** Which cancel date is right when ColdLion and the Order List disagree. Until answered, Oracle uses ColdLion's and says so.
- **Q145.** Albert chooses the factory in Sample Vendor. Oracle may show him what it read in the emails, marked as such; it never fills in the choice, and the person who types the sample request date is not asked. Company rule: [The factory for a sample](https://github.com/popcre/shared-db/blob/main/docs/business-rules/product-development-workflow.md#the-factory-for-a-sample).
- **Q143.** Allowed only with a secure delivery route and nothing broken. The subject is private and is described only on the questions page.

## 2026-12-25 ~8:49 AM EST — private text, AI refusals, sample dates and milestones (Q126, Q127, Q133, Q135)

Albert's exact words, typed in chat:

"Q135: A, do that everywhere"
"Q126: A"
"Q127: c"
"Q133: A. and do a deeper investigation into all milestones in all processes: production, sampling, licensing, or other, and determine if we're capturing all the necessary data points."

What each answer means:

- **Q126, private text stays out.** Oracle leaves private talk (pay, health, family, one person's performance) out of Teams chats, email, ClickUp notes and their files, new and stored. The private lines are cut out and the business text stays. Payroll, personal tax, medical, personal bank, retirement and hiring papers are left out whole. Nobody can ask Oracle about them, the owner included. Business reports stay allowed (Q111). Originals in Microsoft are not touched.
- **Q135, when Meta refuses a call.** Automatically, in this order: both Meta keys; the same model (Muse Ember 1.1) through OpenRouter, only with hosts that do not keep our text; then the backup set in Central Admin. "Everywhere" is applied to every Oracle stage and every other POP application that calls Meta. It extends Q62, which covered PopDAM.
- **Q133, dates and factory in DesignFlow (#2197).** DesignFlow is to record when design files are sent, when a sample is requested and which factory makes it. It fills in what it can by itself and staff enter only the rest. Albert sees a short plan first, with the amount of staff work. The wider investigation covers every milestone of every process.
- **Q127.** Leave it as it is. The subject is private and is described only on the questions page.

## 2026-12-24 ~10:49 PM EST — Oracle may read Teams calls after a private-talk filter (Q115, #520)

Asked whether Oracle may learn from Teams calls. A was: "Yes, but only after a private-talk filter is built and tested. The filter leaves out calls that are mostly private, and private parts of the others, such as pay, health, family or one person's performance. The rest is used the same way as email and Teams chats: Oracle may use it in answers to anyone, but nobody can open or read the transcript. This covers the 20 and all new ones." His exact words:

"Q115: A"

Applied:

- Replaces the 2026-11-24 scope of a list with a summary. The list and summaries stay.
- He was also told: Oracle reads no call until the filter has caught the private calls already known about.
- Filter, limit and test: [comparison](../evals/bakeoffs/2026-12-24-meeting-private-talk.md).

## 2026-12-24 ~10:33 PM EST — meeting recorder unused; remove the fluff from meetings (Q113, #593)

Asked whether he still wants Oracle's own meeting recorder. A was: stop waiting for it, and it stays as it is, unused. His exact words:

"Q113: A. but we need to find a way to use a cheap model or decision model to remove the fluff."

Applied:

- Nothing waits for a recording from the Recall.ai recorder. It is not removed.
- Meeting transcripts get their fluff removed by a cheap model or a decision model, chosen by a logged comparison.
- He did not say here that cleaned meetings go into the Map. He did later that evening (Q115 above).

## 2026-12-24 ~6:05 PM EST — late samples: find the step that failed (Q79, #2197)

Asked whether Oracle should count a one-time allowance on one order or item, such as accepting one late sample, as an exception. The choices were A (count allowances, kept apart from exceptions to a company rule) and B (count only breaks of a standing rule). He picked neither. His exact words:

"Q79: late samples are someone not doing their job correctly. did the factory take too long? did the licensor take too long with their approvals? Did designers not send the design files in time? This is the type of thing we need The Oracle to be looking at and telling us where our process is falling short. This is the perfect use-case for The Oracle."

Applied:

- A late sample is a process failure, not an allowance to file under exceptions.
- Oracle finds which step took too long and reports the pattern: which step, how often, by how much and the suggested fix. This extends his 2026-12-17 ruling on stage times.
- Where the data cannot tell, Oracle says "cause not known". It never guesses.
- Not decided: whether one-time allowances other than late samples are counted.

This records what he decided, not what is built; #2197 shows progress. Business rule: [Late samples](https://github.com/popcre/shared-db/blob/main/docs/business-rules/product-development-workflow.md#late-samples).

## 2026-12-24 ~5:07 PM EST — five answers: Teams files, email attachments, one-to-one questions, transcripts, leftovers

Albert answered five questions in one message. His exact words are quoted.

- **Teams files and chat messages (#2080): "Q65: A".** Choice A as he saw it: "Like email. Oracle may use Teams files and Teams chat messages in answers to anyone, but nobody can read their text or see the file names." Meetings and transcripts were not part of the question.
- **Email attachments (#2047): "Q66: oracle can only read email attachments if the body/text of the email indicates that the attachment contains something that will help The Brain understand something about the company's operations or business process."** The question was about $90 to $160 for the last 30 days of missed attachments; he set this condition instead. It applies to new and old mail. Reading further back than 30 days is not decided.
  **Amended by Q111, about 10:03 PM EST: "A: Read them all."** Asked whether Oracle may read forecasts, retailer scorecards and performance reports attached to emails. Allowed: forecasts, sales sheets, retailer scorecards, performance reports, royalty reports and audit reports. Every other file still needs the sign Q66 asks for.
- **One-to-one questions (#518): "Q61: ORacle (not the other repos) may ask people questions directly in a one-on-one chat."** This frees Oracle's interview bot from the 2026-12-22 group-chat rule. It does not switch the bot on: the 2026-12-13 ruling (staff are asked only after the accuracy work is complete) still holds, as the question told him.
- **Teams meeting transcripts: "Q60: A".** Choice A: "Yes, give both back." An AI session restores the two Microsoft permissions that disappeared on December 14, leaves the file and mail permissions as they are, and checks that a new meeting appears on the list.
- **Old leftovers (#2016): "Q68: A".** Remove the two "Debounce proof" test transcripts, the old Oracle 2 code branch, the unused `oracle-graph` web address and the Trigger.dev setting, saving what is needed to put each back.

These record what he decided, not what is built; the named issues show progress. Business rules: [OPS-10, OPS-13 and OPS-14](https://github.com/popcre/shared-db/blob/main/docs/business-rules/company-operations-and-systems-of-record.md).

## 2026-12-24 ~1:40 PM EST — private ClickUp space: usable company-wide, never shown (#2053)

Asked whether Brain answers to every employee may use tasks from the private ClickUp space, Albert chose B. His exact words: "Q51: B". Choice B as he saw it: "Company-wide, like email. Answers may use the tasks and their files, but nobody gets access to the private space itself."

Applied:

- Tasks of a private space and the files attached to them may inform every employee's answers.
- Their raw text, titles and files are withheld from every brain API reply, as for email (`apps/brain/brain/mail_privacy.py`). Users get what the Brain established, with the system and date. When Oracle does not know whether a task's space is private, it withholds.
- Not covered: ClickUp Docs, which keep their own permission, and anything ClickUp refused us.

## 2026-12-17 ~11:00 AM EST — what the finished system is for (#768)

Albert's answers to big-picture questions. Quotation marks show his exact words; the rest are options he picked.

- **Main job:** answer like a veteran, spot trouble early, advise the owner on the company. He did not pick "do the routine work itself".
- **Real practice or the wanted way:** "you've gotten to a central reason for this system: after seeing the WHOLE BIG picture of the company (which no human can keep in their brain), what does Oracle think is the best way for the company to work in each particular business function?"
- **What "best" means most:** faster to the customer, and fewer costly mistakes.
- **Whose job a question is:** "depends on the content of those 'many questions'. If they have to do with licensing ("would the licensor approve this?", "is this in our contract?", "what are the specific reasons the licensor called out for rejecting this?") then that's her job." For questions that are not licensing judgment (finding a file, checking a status), Oracle answers them and also shows what to fix.
- **Starting production before licensor approval:** "me or sales decides, but licensing has to know to bring it to our attention. it should be rare if we're doing our job right. designflow PLM tracking functions are supposed to alert us in advance when it looks like there will be trouble. If we keep running into a problem, the system should automatically find a pattern, for example: every time we do a 3D product we budget (in the stages lists) 15 days for sampling and it takes on average 21 days. suggest us to change the stage, and why."
- **Who hears about trouble first** (the person who can fix it, their manager, or the owner): "all 3 at the same time".
- **When unsure:** ask the people involved.

These describe the finished system. They do not lift the 2026-12-13 ruling against contacting approvers before Albert has checked the work.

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

## 2026-12-11 — POP Admin is the only place for models, endpoints and keys (#1363)

Albert's exact words, recorded on issue #1363:

"remove the hardcoded defaults so the screen is the only place the code looks for models, endpoints, and keys"

- "The screen" is POP Admin, AI Settings.
- Oracle's code holds no model name, endpoint or key, and no fallback for one. A finding or change that writes a model name into the code, or accepts only one named model, goes against this ruling.
- The choice of a model is made on that screen, so a check may ask whether a seat is filled, never which model it holds.
