"""Shared fixtures for SQL relationship and visibility tests."""

from __future__ import annotations

from typing import Any

from test_flat import _seed_text


def _chunk_of(db: Any, source_id: str) -> str:
    return str(
        db.execute(
            "SELECT id FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal LIMIT 1",
            (source_id,),
        ).fetchone()[0]
    )


def _entity(
    db: Any,
    entity_type: str,
    name: str,
    *,
    description: str = "",
    mentions: int = 1,
    sources: int = 1,
) -> str:
    row = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, description, "
        "mention_count, source_count) VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (entity_type, name, description, mentions, sources),
    ).fetchone()
    db.commit()
    return str(row[0])


def _mention(
    db: Any,
    source_id: str,
    entity_type: str,
    surface: str,
    entity_id: str,
) -> str:
    row = db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
        "normalized_name, quote, entity_id) "
        "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (
            _chunk_of(db, source_id),
            entity_type,
            surface,
            surface.lower().strip(),
            f"{surface} was mentioned.",
            entity_id,
        ),
    ).fetchone()
    db.commit()
    return str(row[0])


def _relation(
    db: Any,
    source_id: str,
    from_mention: str,
    to_mention: str,
    rel_type: str,
    description: str,
    *,
    stance: str = "practice",
    confidence: float = 0.9,
    quote: str = "quoted line",
) -> None:
    db.execute(
        "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, "
        "rel_type, description, stance, confidence, quote) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            _chunk_of(db, source_id),
            from_mention,
            to_mention,
            rel_type,
            description,
            stance,
            confidence,
            quote,
        ),
    )
    db.commit()


def _seed_approval_map(db: Any) -> dict[str, str]:
    """Two sources naming the same approval, one Person, one Step, one Issue."""
    procedure = _seed_text(db, "The Licensing Manager reviews the package.", "proc")
    transcript = _seed_text(db, "Jessica files the sign-off after the review.", "tx")
    jessica = _entity(
        db,
        "Person",
        "Jessica Smith (Licensing Manager)",
        description="Licensing manager.",
        mentions=2,
        sources=2,
    )
    step = _entity(db, "Step", "approval step", mentions=2, sources=2)
    issue = _entity(
        db, "Issue", "the approval step is the bottleneck", mentions=1, sources=1
    )
    j_m1 = _mention(db, procedure, "Person", "Jessica Smith", jessica)
    j_m2 = _mention(db, transcript, "Person", "Jessica", jessica)
    s_m1 = _mention(db, procedure, "Step", "approval step", step)
    s_m2 = _mention(db, transcript, "Step", "the approval step", step)
    i_m1 = _mention(
        db, transcript, "Issue", "the approval step is the bottleneck", issue
    )
    _relation(
        db,
        procedure,
        j_m1,
        s_m1,
        "PERFORMS",
        "Jessica reviews the package",
        stance="policy",
        confidence=0.9,
        quote="The Licensing Manager reviews the package.",
    )
    _relation(
        db,
        transcript,
        j_m2,
        s_m2,
        "PERFORMS",
        "Jessica records the sign-off",
        stance="practice",
        confidence=0.8,
        quote="Jessica files the sign-off after the review.",
    )
    _relation(
        db,
        transcript,
        j_m2,
        i_m1,
        "CAUSES",
        "Jessica's step is the stall",
        stance="report",
        confidence=0.75,
        quote="Jessica files the sign-off after the review.",
    )
    _relation(
        db,
        transcript,
        i_m1,
        s_m2,
        "BLOCKED_BY",
        "the bottleneck is the approval step",
        stance="report",
        confidence=0.7,
        quote="Jessica files the sign-off after the review.",
    )
    return {"jessica": jessica, "step": step, "issue": issue}
