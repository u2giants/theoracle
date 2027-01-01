"""How each ``cmap`` table forgets a document that is withdrawn or restricted (#2263).

Text written from a document must stop being readable with it. Every table is
listed here with one rule, and ``tests/test_source_text_register.py`` fails
when a table is missing, so a new one cannot be added without deciding.

The rules:

- ``read_time``: every reader checks the documents behind the row.
- ``on_withdrawal``: the row or its text goes when a document closes.
- ``swept``: a job or a time limit removes it.
- ``evidence_row``: it belongs to one document. A permanent deletion takes it
  along, and until then readers join it to that document's access.
- ``not_shown``: it holds words from documents, but no page or answer returns
  them, or only an administrator's page does.
- ``written_by_a_person``: a person wrote it, and it is theirs to change.
- ``no_document_text``: names, numbers, ids and states only.

``enforced_by`` names what applies a rule of the first three kinds.
"""

from __future__ import annotations

from typing import NamedTuple


class Rule(NamedTuple):
    kind: str
    reason: str
    enforced_by: str = ""


KINDS = (
    "read_time",
    "on_withdrawal",
    "swept",
    "evidence_row",
    "not_shown",
    "written_by_a_person",
    "no_document_text",
)
ENFORCED = ("read_time", "on_withdrawal", "swept")

_RETRACT = "brain.intake.retract:retract_or_delete_source_data"

REGISTER: dict[str, Rule] = {
    # ---- text written from several documents
    "sample_delay": Rule(
        "on_withdrawal", "The reading holds dated proof from mail; withdrawn proof goes at once.",
        "brain.late_samples:purge_withdrawn_sources",
    ),
    "intake_item_revision": Rule(
        "on_withdrawal", "Prior sanitized mail is held for collection; mandatory erasure clears it.",
        "brain.intake.retract:erase_intake_item_revisions",
    ),
    "community": Rule(
        "on_withdrawal", "A report mixes its sources, so it is blanked and written again.",
        "brain.intake.mail_copies:drop_reports_for_sources",
    ),
    "entity": Rule(
        "on_withdrawal", "The description goes; the name is a fact of the shared map.",
        "brain.intake.retract:_clear_orphan_entities",
    ),
    "translation": Rule(
        "on_withdrawal", "Goes with the description or report it translates.",
        "brain.intake.retract:_clear_orphan_entities",
    ),
    "process_flow": Rule(
        "on_withdrawal",
        "Loses what the document said, and its summarised steps, unless a newer copy "
        "took its place.",
        "brain.flow_words:forget_flow_words",
    ),
    "flow_step": Rule(
        "on_withdrawal",
        "A step keeps only the words of a document that is still open, that a newer copy "
        "replaced, or that a live message of the same conversation still says.",
        "brain.flow_words:_drop_words",
    ),
    "proactive_run": Rule(
        "on_withdrawal", "A digest quotes its findings, so the run stops being shown.",
        "brain.visibility:_forget_shared_text",
    ),
    "business_term": Rule(
        "on_withdrawal", "A draft goes. A term an administrator approved is theirs to change.",
        "brain.visibility:_forget_shared_text",
    ),
    "process_reality_snapshot": Rule(
        "on_withdrawal", "Counts over many events; quotes are read from live events.", _RETRACT,
    ),
    "metric_def": Rule("on_withdrawal", "A number read from a file goes with the file.", _RETRACT),
    "answer_trace": Rule(
        "on_withdrawal",
        "Administrators only. Titles go with any source it lists; who asked, when and the ids "
        "stay. A deletion or permanent erasure takes the whole row.",
        _RETRACT,
    ),
    "recommendation": Rule(
        "read_time", "Shown only to a reader of all its sources; unknown sources hide it.",
        "brain.recommend.follow_up:card_shown_sql",
    ),
    "recommendation_check": Rule(
        "read_time", "Counts and a sentence, shown only on its recommendation.",
        "brain.recommend.follow_up:card_shown_sql",
    ),
    "recommendation_event": Rule("written_by_a_person", "A decision and the note on it."),
    "open_question": Rule(
        "read_time", "Shown only to a reader of all its sources; unknown sources hide it.",
        "brain.disagreement_read:question_shown_sql",
    ),
    "insight": Rule(
        "read_time", "Shown only to a reader of all its sources.", "brain.insights:load_insights",
    ),
    "gap": Rule(
        "read_time", "Shown only to a reader of all its sources.", "brain.gaps:load_gaps",
    ),
    "contradiction": Rule(
        "read_time", "Shown only to a reader of both sides.",
        "brain.disagreement_read:disagreement_evidence",
    ),
    "conversation_turn": Rule(
        "read_time", "An answer is blanked when read, and daily, once a source closes.",
        "brain.conversations:refresh_unanswered",
    ),
    "eval_question": Rule(
        "read_time", "Titles nobody may read are left out; a person approves the words.",
        "brain.api.eval:_screened",
    ),
    "usage_learning": Rule(
        "swept", "Search words that only change the order of results; checked weekly.",
        "brain.learnings:_prune",
    ),
    "flex_result_cache": Rule(
        "swept", "Raw model replies, kept for a few hours to resume a job.",
        "brain.llm_batch:FLEX_CACHE_HOURS",
    ),
    # ---- belongs to one document
    "source": Rule("evidence_row", "The document itself, with its access."),
    "chunk": Rule("evidence_row", "A passage of one document."),
    "mention": Rule("evidence_row", "A quote from one passage."),
    "relation": Rule("evidence_row", "A quote from one passage."),
    "extraction": Rule("evidence_row", "What a model read in one passage."),
    # What the clean-up of old table names took out, kept only for its undo. Triggers in
    # sql/193 forget it when its document closes or its passage changes.
    "removed_mention": Rule("not_shown", "Only the undo reads it; it goes when its document closes."),
    "removed_entity": Rule("not_shown", "Only the undo reads it; it goes with its last mention."),
    "removed_entity_alias": Rule("not_shown", "Only the undo reads it; it goes with its mentions."),
    "removed_resolve_decision": Rule("not_shown", "Only the undo reads it; it goes with its mention."),
    "decision_record": Rule("evidence_row", "One quoted decision; also retired on withdrawal."),
    "decision_repeat": Rule("evidence_row", "Where one message repeats a standing rule."),
    "process_event": Rule("evidence_row", "One quoted event; also deleted on withdrawal."),
    "process_object_link": Rule("evidence_row", "One quoted link; also retired on withdrawal."),
    "commitment": Rule(
        "evidence_row",
        "One to-do from one call, listed for administrators while that call is open. "
        "The quote of the call that closed it goes when that call is deleted.",
    ),
    "source_parent_link": Rule("evidence_row", "Where one file is attached, and its access."),
    # ---- held, never returned to staff
    "intake_item": Rule("not_shown", "The collected message, kept to rebuild its conversation."),
    "held_report": Rule(
        "not_shown",
        "A report's text while it is off view and asked about cut or deleted lines; "
        "erasing or changing a source deletes it, except a mail deletion it waits out.",
    ),
    "standing_rule_text": Rule(
        "not_shown", "Approved wordings of a notice, only compared with new messages."
    ),
    "intake_thread": Rule("not_shown", "Conversation titles and verdicts for administrators."),
    "clickup_task_event": Rule("not_shown", "Collected task history, used to rebuild events."),
    "clickup_process_capture": Rule(
        "not_shown", "Collected task state; a search uses a name only while the task is open.",
    ),
    "exchange_reading": Rule("not_shown", "Who asks whom, read by jobs only."),
    "party": Rule("not_shown", "Who a correspondent is, read by jobs only."),
    "transcript_candidate": Rule("not_shown", "Meetings awaiting intake; administrators only."),
    "teams_intake": Rule("not_shown", "Interview answers on their way to becoming a source."),
    "interview_turn": Rule("not_shown", "An interview, between Oracle and one employee."),
    "eval_run": Rule("not_shown", "Test answers; employees get the scores without them."),
    "job": Rule("not_shown", "Job inputs; an attachment's text is removed on withdrawal."),
    "message_file": Rule("not_shown", "Which file a message carried."),
    "clickup_content_item": Rule("not_shown", "Which page or file was collected, and its state."),
    # ---- written by a person
    "answer_feedback": Rule("written_by_a_person", "An employee's rating and question."),
    "authority_rule": Rule("written_by_a_person", "Which system decides what."),
    "company_constitution": Rule("written_by_a_person", "The approved company text."),
    "conformance_rule": Rule("written_by_a_person", "A rule an administrator set."),
    "correction": Rule("written_by_a_person", "A correction to the map."),
    "correction_note": Rule("written_by_a_person", "An employee's note, and its review."),
    "function": Rule("written_by_a_person", "The department list."),
    "review_flag": Rule("written_by_a_person", "An employee's flag."),
    "structured_mapping": Rule("written_by_a_person", "How to read a spreadsheet."),
    "understanding_correction": Rule("written_by_a_person", "A correction to a reading."),
    # ---- names, numbers, ids and states
    **{
        name: Rule("no_document_text", reason)
        for reason, names in {
            "Links a passage or document to a label.": (
                "chunk_function", "chunk_kind", "chunk_passage", "source_function",
                "source_version", "colab_lease_item", "passage_backfill", "passage_signature",
                "passage_vector", "entity_vector", "entity_vector_backfill", "rollup_change",
                "entity_signature", "entity_signature_backfill",
            ),
            "Names and links in the shared map; readers check their evidence.": (
                "entity_alias", "entity_function", "entity_recount", "entity_repair",
                "party_alias",
                "person_role_map", "relation_cardinality", "relation_fact",
                "relation_fact_dirty", "resolve_decision",
            ),
            "Item numbers, stages and counts.": (
                "metric_value", "process_coverage", "process_event_object", "process_object",
                "stage_timing_finding", "function_coverage", "question_list_key", "question_list_before_names",
            ),
            "Settings, positions and states of jobs and collectors.": (
                "ai_cost_daily", "clickup_webhook", "colab_lease", "community_clustering", "connector_state",
                "conversation", "conversation_messages", "email_conversation_alias", "employee_flags", "eval_approver",
                "google_free_day", "graph_version", "intake_roster", "interview_conversation", "interview_send",
                "interview_setting", "mail_folder_cursor", "mail_occurrence",
                "mailbox_freshness", "mcp_usage", "model_route_guard", "model_seat",
                "openai_batch_item", "private_check", "proactive_job", "rights_version", "schema_file",
                "spending_report", "standing_rule",
                "teams_conversation", "worker_process", "worker_setting",
            ),
        }.items()
        for name in names
    },
}
