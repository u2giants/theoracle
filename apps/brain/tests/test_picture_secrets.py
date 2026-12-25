"""#2047: a mail or Teams picture is checked locally before any provider sees it."""

from __future__ import annotations

import base64
import io
import os
import shutil
import subprocess
import zipfile
from collections.abc import Callable
from typing import Any

import pytest
from PIL import Image, ImageDraw, ImageFont
from test_read import build_pptx

from brain.read import picture_secrets, vision
from brain.read.pipeline import handle_read_source, read_chunks

pytestmark = pytest.mark.skipif(
    shutil.which("tesseract") is None and not os.environ.get("CI"),
    reason="needs tesseract; CI and the brain image install it",
)

SECRET_LINES = ["Vendor portal sign-in", "User name: buyer01", "Password: Qx7-Test-41"]
KEY_LINES = ["API settings", "sk-test-abcdefghijklmnopqrstuvwx0123"]
PLAIN_LINES = ["Style MQZ48-1201", "Status: Approved", "Reset your password by Friday."]


def _image(lines: list[str], fg: str = "black", bg: str = "white") -> Image.Image:
    image = Image.new("RGB", (700, 40 + 36 * len(lines)), bg)
    draw = ImageDraw.Draw(image)
    for n, line in enumerate(lines):
        draw.text((20, 20 + 36 * n), line, fill=fg, font=ImageFont.load_default(18))
    return image


def _saved(lines: list[str], fmt: str = "PNG") -> bytes:
    out = io.BytesIO()
    _image(lines).save(out, format=fmt)
    return out.getvalue()


def _pdf(lines: list[str]) -> bytes:
    return _saved(lines, "PDF")


def _slides(lines: list[str]) -> bytes:
    return build_pptx([["Agenda"], ["Status"]], _saved(lines))


def _zipped(lines: list[str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("shot.png", _saved(lines))
    return out.getvalue()


KINDS = [("image", _saved), ("pdf", _pdf), ("zip", _zipped), ("pptx", _slides)]


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every request that would have reached the vision provider."""
    calls: list[Any] = []

    def post(messages: Any, settings: Any, **_: Any) -> dict[str, Any]:
        calls.append(messages)
        return {"choices": [{"message": {"content": '{"page_text": "Status: Approved"}'}}]}

    monkeypatch.setattr(vision, "_post_chat", post)
    return calls


@pytest.mark.parametrize("lines", [SECRET_LINES, KEY_LINES])
@pytest.mark.parametrize(("kind", "build"), KINDS)
def test_picture_showing_a_credential_never_reaches_the_provider(
    sent: list[Any], kind: str, build: Callable[[list[str]], bytes], lines: list[str]
) -> None:
    with (
        picture_secrets.screen_pictures(),
        pytest.raises(picture_secrets.PictureSecretError),
    ):
        read_chunks(kind, build(lines))
    assert sent == []


def _large(lines: list[str], size: int) -> bytes:
    """A textured picture over the provider's limits, with print near one corner."""
    image = Image.effect_noise((900, 500), 60).resize((9000, 5000)).convert("RGB")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size)
    draw.rectangle((2300, 2900, 2400 + 24 * size, 3000 + 2 * size * len(lines)), "white")
    for n, line in enumerate(lines):
        draw.text((2350, 2950 + 2 * size * n), line, fill="black", font=font)
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=90)
    return out.getvalue()


@pytest.mark.parametrize("size", [40, 160])
def test_a_very_large_picture_is_checked_at_the_size_it_is_sent(
    sent: list[Any], monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    """The check ran past its time limit on the full size, so such files failed (#2047)."""
    checked: list[tuple[int, int]] = []
    real = picture_secrets._prepare

    def prepare(data: bytes) -> Any:
        with Image.open(io.BytesIO(data)) as image:
            checked.append(image.size)
        return real(data)

    monkeypatch.setattr(picture_secrets, "_prepare", prepare)
    with picture_secrets.screen_pictures():
        with pytest.raises(picture_secrets.PictureSecretError):
            read_chunks("image", _large(SECRET_LINES, size))
        assert sent == []
        read_chunks("image", _large(PLAIN_LINES, size))
    url = sent[0][0]["content"][1]["image_url"]["url"]
    with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as image:
        assert checked[-1] == image.size and max(image.size) <= vision.MAX_SENT_PIXELS


def test_tiles_cover_a_large_picture_and_overlap() -> None:
    starts = picture_secrets._starts(8000)
    assert starts[0] == 0 and starts[-1] + picture_secrets.TILE == 8000
    assert all(b - a <= picture_secrets.TILE - 600 for a, b in zip(starts, starts[1:], strict=False))
    assert picture_secrets._starts(1500) == [0]


def test_dark_screenshot_is_held_back_too(sent: list[Any]) -> None:
    out = io.BytesIO()
    _image(SECRET_LINES, "#dddddd", "#1e1e1e").save(out, format="PNG")
    with (
        picture_secrets.screen_pictures(),
        pytest.raises(picture_secrets.PictureSecretError),
    ):
        read_chunks("image", out.getvalue())
    assert sent == []


@pytest.mark.parametrize(("kind", "build"), KINDS)
def test_ordinary_picture_is_still_read(
    sent: list[Any], kind: str, build: Callable[[list[str]], bytes]
) -> None:
    with picture_secrets.screen_pictures():
        chunks = read_chunks(kind, build(PLAIN_LINES))
    assert len(sent) == 1 and any("Approved" in c.text for c in chunks)


def test_only_the_checked_frame_of_an_animated_picture_is_sent(sent: list[Any]) -> None:
    out = io.BytesIO()
    _image(PLAIN_LINES).save(
        out, format="GIF", save_all=True, append_images=[_image(SECRET_LINES)]
    )
    with picture_secrets.screen_pictures():
        read_chunks("image", out.getvalue())
    url = sent[0][0]["content"][1]["image_url"]["url"]
    with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as image:
        assert image.format == "PNG" and getattr(image, "n_frames", 1) == 1


def test_picture_whose_check_times_out_is_not_sent(
    sent: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow(*_: Any, **__: Any) -> Any:
        raise subprocess.TimeoutExpired("tesseract", 60)

    monkeypatch.setattr(picture_secrets.subprocess, "run", slow)
    with picture_secrets.screen_pictures(), pytest.raises(vision.VisionError):
        read_chunks("image", _saved(PLAIN_LINES))
    assert sent == []


def test_unchecked_picture_is_not_sent(
    sent: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(*_: Any, **__: Any) -> Any:
        raise FileNotFoundError

    monkeypatch.setattr(picture_secrets.subprocess, "run", missing)
    with (
        picture_secrets.screen_pictures(),
        pytest.raises(picture_secrets.LocalReaderMissingError),
    ):
        read_chunks("image", _saved(PLAIN_LINES))
    assert sent == []


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("sk-proj -CSZEEsHebXYSXNND 1NNMT622NnbP4CGm9eSv", True),
        ("xoxb-aC]UtcKgLWS5de7 fsOssBQocBDskSvHSGK2z", True),
        ("sk-size 2 packaging materials for the new line", False),
        ("pk-12 pieces per inner carton and 24 per master", False),
        ("The secret to this finish is two coats of 40 grit", False),
    ],
)
def test_key_broken_up_by_the_local_reader_is_still_seen(text: str, secret: bool) -> None:
    assert picture_secrets._shows_credential(text) is secret


@pytest.mark.parametrize("origin", ["email", "teams_chat"])
@pytest.mark.parametrize("lines", [SECRET_LINES, PLAIN_LINES])
def test_message_picture_with_a_credential_is_withheld(
    db: Any,
    storage: Any,
    sent: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    origin: str,
    lines: list[str],
) -> None:
    from brain.intake import email_files
    from brain.read import pipeline

    monkeypatch.setattr(email_files, "may_read", lambda source_id: True)
    monkeypatch.setattr(pipeline, "check_new_text", lambda source_id, texts: "passed")
    monkeypatch.setattr(pipeline, "embed_and_store", lambda *a, **k: None)
    monkeypatch.setattr(
        pipeline.function_assign_mod, "assign_sources_functions", lambda *a, **k: None
    )
    db.execute("DELETE FROM cmap.message_file")
    storage.upload("p/shot.png", _saved(lines), "image/png")
    sid = db.execute(
        "INSERT INTO cmap.source (kind, title, original_filename, storage_path, sha256, "
        "bytes, read_state, origin, provider_item_type) VALUES ('image', 'shot', 'shot.png', "
        "'p/shot.png', 'picture-sha', 1, 'queued', %s, 'attachment') RETURNING id::text",
        (origin,),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.message_file (origin, message_ref, thread_key, file_ref, surface, "
        "name_key, sha256, status, source_id) VALUES (%s, 'm1', 't1', 'f1', 'inline', "
        "'shot.png', 'picture-sha', 'ready', %s::uuid)",
        (origin, sid),
    )
    db.commit()
    handle_read_source({"id": None, "payload": {"source_id": sid}})
    held = db.execute("SELECT status, gap_reason FROM cmap.message_file").fetchall()
    kept = db.execute(
        "SELECT count(*) FROM cmap.source WHERE id = %s::uuid", (sid,)
    ).fetchone()
    db.execute("DELETE FROM cmap.message_file")
    db.commit()
    if lines is SECRET_LINES:
        assert sent == [] and held == [("gap", message_gap())] and kept == (0,)
        assert storage.list() == []
    else:
        assert len(sent) == 1 and held == [("ready", None)] and kept == (1,)


def message_gap() -> str:
    from brain.intake.message_files import GAP_SECRET

    return GAP_SECRET
