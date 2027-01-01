"""Credential screening before mailbox copies and revisions are stored."""

import pytest

from brain.intake.screen import (
    EMPTY_HASH,
    REDACTED_CREDENTIAL,
    SECRET,
    contains_secret,
    screen,
)


@pytest.mark.parametrize("gap", [" ", "\n", "\r\n  "])
@pytest.mark.parametrize(
    "value", ["synthetic,tail", "synthetic;tail", "synthetic,part;tail"]
)
def test_whole_password_is_removed_from_text_and_raw(gap: str, value: str) -> None:
    text = f"Password:{gap}{value} PO-98441202"
    raw = {"uniqueBody": {"content": text}, "body": {"content": f"<p>{text}</p>"}}
    assert contains_secret(text, raw)
    body, cleaned, digest, drop = screen(text, raw, "old")
    assert drop is None and body == f"{REDACTED_CREDENTIAL} PO-98441202"
    assert cleaned["uniqueBody"]["content"] == body
    assert cleaned["body"]["content"] == f"<p>{body}</p>"
    assert screen(body, cleaned, digest) == (body, cleaned, digest, None)


def test_graph_envelope_does_not_turn_a_password_into_business_text() -> None:
    text = "password:\nsynthetic,part;tail"
    raw = {
        "id": "copy",
        "internetMessageId": "message",
        "sentDateTime": "synthetic",
        "isDraft": False,
        "hasAttachments": False,
        "toRecipients": [],
        "ccRecipients": [],
        "internetMessageHeaders": [],
        "@odata.etag": "version",
        "uniqueBody": {"content": text},
    }
    assert screen(text, raw, "old") == ("", {}, EMPTY_HASH, SECRET)
    raw["body"] = {"content": f"{text}\nPO-98441202"}
    body, cleaned, _, drop = screen(text, raw, "old")
    assert drop is None and body == REDACTED_CREDENTIAL
    assert cleaned["body"]["content"] == f"{body}\nPO-98441202"


def test_punctuation_can_also_separate_credentials() -> None:
    text = "PO-98441202 password:first,part;Authorization: Bearer second"
    body, _, _, drop = screen(text, {}, "old")
    assert drop is None
    assert body == f"PO-98441202 {REDACTED_CREDENTIAL};{REDACTED_CREDENTIAL}"
