"""The code of a picture inside an email is never stored as a name (#3071)."""

from __future__ import annotations

import pytest

from brain.extract.flat import mentions_from_entities
from brain.extract.normalize import is_picture_code
from brain.extract.relations import KnownMention, validate_response

CODES = [
    "cid:image054.png@01DD97BE.CE398740",
    "[cid:image003.png@01DD5737.9ABDF120]",
    "Cid:image077.png@01DD97BE.CE398740",
    "cid:f_mk3x9a0b1",
    "image054.png",
    "[image001.jpg]",
    "IMAGE002.PNG",
    "image058.png@01DD97BE.CE398740",
    "054.png@01DD97BE.CE398740",
]
NAMES = [
    "Moana mug front.jpg",
    "Image002.png Foam-board Layout Example",
    "BG113DYLS01.png",
    "054.png",
    "image library",
    "image001 final artwork.png",
    "image001.pdf",
    "CID:48213",
    "Artwork for image001.png",
]


@pytest.mark.parametrize("name", CODES)
def test_a_picture_code_is_known(name: str) -> None:
    assert is_picture_code(name)


@pytest.mark.parametrize("name", NAMES)
def test_a_real_name_is_not_a_picture_code(name: str) -> None:
    assert not is_picture_code(name)


@pytest.mark.parametrize(
    ("name", "kept"), [*((c, 0) for c in CODES), *((n, 1) for n in NAMES)]
)
def test_the_first_reading_stores_only_real_names(name: str, kept: int) -> None:
    text = f"Please see {name} for the sample."
    found = mentions_from_entities(
        text, [{"text": name, "type": "Artifact", "confidence": 0.9}]
    )
    assert len(found) == kept


@pytest.mark.parametrize(
    ("name", "kept"), [(CODES[0], 0), (CODES[4], 0), (NAMES[0], 1)]
)
def test_the_link_reading_stores_no_code_and_no_link_to_one(
    name: str, kept: int
) -> None:
    text = f"Emma sent {name} to the factory."
    known = {
        "m1": KnownMention(
            key="m1",
            mention_id="1",
            entity_type="Person",
            name="Emma",
            normalized_name="emma",
        )
    }
    payload = {
        "new_mentions": [
            {"key": "n1", "type": "Artifact", "name": name, "quote": text}
        ],
        "relations": [
            {
                "from": "m1",
                "to": "n1",
                "type": "PRODUCES",
                "stance": "practice",
                "quote": text,
                "description": "Emma sent it.",
                "confidence": 0.9,
            }
        ],
    }
    relations, mentions, drops = validate_response([("c1", text)], known, payload)
    assert (len(mentions), len(relations)) == (kept, kept)
    assert not any(drops.values())


@pytest.mark.parametrize(("name", "kept"), [("image001.png", 0), ("BG113DYLS01.png", 1)])
def test_links_to_stored_mentions_exclude_picture_codes(name: str, kept: int) -> None:
    text = f"Emma sent {name} to the factory."
    known = {
        "m1": KnownMention("m1", "1", "Person", "Emma", "emma"),
        "m2": KnownMention("m2", "2", "Artifact", name, name.casefold()),
    }
    payload = {
        "relations": [
            {
                "from": "m1",
                "to": "m2",
                "type": "PRODUCES",
                "stance": "practice",
                "quote": text,
                "description": "Emma sent it.",
                "confidence": 0.9,
            }
        ]
    }
    relations, _, drops = validate_response([("c1", text)], known, payload)
    assert len(relations) == kept
    assert not any(drops.values())
