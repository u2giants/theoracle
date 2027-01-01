"""#2047: a mail or Teams picture is checked locally before any provider sees it."""

from __future__ import annotations

import base64
import io
import os
import shutil
import subprocess
import threading
import time
import zipfile
from collections.abc import Callable
from typing import Any

import pytest
from PIL import Image, ImageDraw, ImageFont
from test_read import build_pptx

from brain.read import pdf, picture_secrets, vision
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


def _large_png(width: int = 6000, height: int = 6000) -> bytes:
    """A large synthetic PNG that triggers tiling (> WHOLE_PIXELS)."""
    image = Image.new("RGB", (width, height), "white")
    out = io.BytesIO()
    image.save(out, format="PNG", compress_level=1)
    return out.getvalue()


def _png_size(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as image:
        return image.size


class _FakeProc:
    """Minimal Popen double tracking termination, kill, and wait calls."""

    def __init__(
        self,
        communicate_fn: Callable[[bytes | None, float | None], tuple[bytes, bytes]],
        *,
        ignore_terminate: bool = False,
    ) -> None:
        self._communicate_fn = communicate_fn
        self._ignore_terminate = ignore_terminate
        self.stopped = threading.Event()
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False
        self.waited = False

    def poll(self) -> int | None:
        return self.returncode

    def communicate(
        self, input: bytes | None = None, timeout: float | None = None
    ) -> tuple[bytes, bytes]:
        stdout, stderr = self._communicate_fn(input, timeout)
        if self.returncode is None:
            self.returncode = 0
        return stdout, stderr

    def terminate(self) -> None:
        self.terminated = True
        if not self._ignore_terminate:
            self.returncode = -15
            self.stopped.set()

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9
        self.stopped.set()

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is None and timeout is not None:
            if not self.stopped.wait(timeout):
                raise subprocess.TimeoutExpired("tesseract", timeout)
        self.waited = True
        return 0 if self.returncode is None else self.returncode


@pytest.mark.parametrize("reader", ["image", "pdf"])
def test_picture_whose_check_times_out_is_not_sent(
    sent: list[Any], monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    procs: list[_FakeProc] = []

    def slow(*_: Any, **__: Any) -> _FakeProc:
        calls = 0

        def comm(data: bytes | None, timeout: float | None) -> tuple[bytes, bytes]:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise subprocess.TimeoutExpired("tesseract", 60)
            return (b"", b"")

        proc = _FakeProc(comm)
        procs.append(proc)
        return proc

    monkeypatch.setattr(picture_secrets.subprocess, "Popen", slow)
    data = _saved(PLAIN_LINES)
    with picture_secrets.screen_pictures(), vision.collect_read_notes() as notes:
        with pytest.raises(vision.VisionError):
            if reader == "pdf":
                pdf._read_pages([pdf._Page(1, "Native text", data, False)], None)
            else:
                read_chunks("image", data)
    assert notes == []
    assert sent == []
    assert procs and all(p.killed and p.waited for p in procs)


def test_unchecked_picture_is_not_sent(
    sent: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(*_: Any, **__: Any) -> Any:
        raise FileNotFoundError

    monkeypatch.setattr(picture_secrets.subprocess, "Popen", missing)
    with (
        picture_secrets.screen_pictures(),
        pytest.raises(picture_secrets.LocalReaderMissingError),
    ):
        read_chunks("image", _saved(PLAIN_LINES))
    assert sent == []


def test_bounded_tile_buffering_and_thumbnail_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _large_png(6000, 4000)
    thumb_size = (2600, 1733)
    tile_size = (2600, 2600)
    tile_count = len(picture_secrets._starts(6000)) * len(picture_secrets._starts(4000))
    assert tile_count == 6

    ordered_jobs = [( _png_size(png), layout) for png, layout in picture_secrets._jobs(data)]
    assert ordered_jobs == (
        [(thumb_size, "3"), (thumb_size, "11")]
        + [(tile_size, "3")] * tile_count
        + [(tile_size, "11")] * tile_count
    )

    real_prepare = picture_secrets._prepare
    lock = threading.Lock()
    produced_tiles = 0
    finished_tiles = 0
    peak_buffered_tiles = 0
    in_flight = 0
    peak_in_flight = 0
    seen: list[tuple[tuple[int, int], str]] = []
    pass_no = 0

    def tracked_prepare(raw: bytes) -> Any:
        nonlocal pass_no, produced_tiles, peak_buffered_tiles
        pass_no += 1
        current_pass = pass_no
        for idx, png in enumerate(real_prepare(raw)):
            assert png.startswith(b"\x89PNG\r\n\x1a\n")
            if not (current_pass > 1 and idx == 0) and idx > 0:
                with lock:
                    produced_tiles += 1
                    peak_buffered_tiles = max(
                        peak_buffered_tiles, produced_tiles - finished_tiles
                    )
            yield png

    def fake_popen(args: list[str], **_: Any) -> _FakeProc:
        layout = args[args.index("--psm") + 1]

        def comm(png: bytes | None, _timeout: float | None) -> tuple[bytes, bytes]:
            nonlocal in_flight, peak_in_flight, finished_tiles
            assert png is not None
            size = _png_size(png)
            with lock:
                in_flight += 1
                peak_in_flight = max(peak_in_flight, in_flight)
            time.sleep(0.02)
            with lock:
                in_flight -= 1
                seen.append((size, layout))
                if size == tile_size:
                    finished_tiles += 1
            return (b"Status: Approved", b"")

        return _FakeProc(comm)

    monkeypatch.setattr(picture_secrets, "_prepare", tracked_prepare)
    monkeypatch.setattr(picture_secrets.subprocess, "Popen", fake_popen)
    with picture_secrets.screen_pictures():
        picture_secrets.check_picture(data)

    assert len(seen) == 2 + 2 * tile_count
    assert seen.count((thumb_size, "3")) == 1
    assert seen.count((thumb_size, "11")) == 1
    assert seen.count((tile_size, "3")) == tile_count
    assert seen.count((tile_size, "11")) == tile_count
    assert peak_in_flight <= 4
    assert peak_buffered_tiles <= 4


def test_large_image_psm11_only_secret_still_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    image = Image.new("RGB", (6000, 6000), "white")
    draw = ImageDraw.Draw(image)
    draw.text(
        (5500, 5800),
        "sk-test-abcdefghijklmnopqrstuvwx0123",
        fill="black",
        font=ImageFont.load_default(24),
    )
    out = io.BytesIO()
    image.save(out, format="PNG", compress_level=1)
    data = out.getvalue()

    real_prepare = picture_secrets._prepare
    tiles = list(real_prepare(data))
    bottom_right_tile = tiles[-1]
    seen_layouts: list[str] = []
    lock = threading.Lock()

    def fake_popen(args: list[str], **_: Any) -> _FakeProc:
        layout = args[args.index("--psm") + 1]

        def comm(png: bytes | None, _timeout: float | None) -> tuple[bytes, bytes]:
            with lock:
                seen_layouts.append(layout)
            if layout == "11" and png == bottom_right_tile:
                return (b"sk-test-abcdefghijklmnopqrstuvwx0123", b"")
            return (b"Status: Approved", b"")

        return _FakeProc(comm)

    monkeypatch.setattr(picture_secrets.subprocess, "Popen", fake_popen)
    with (
        picture_secrets.screen_pictures(),
        pytest.raises(picture_secrets.PictureSecretError),
    ):
        picture_secrets.check_picture(data)
    tile_count = len(tiles) - 1
    assert seen_layouts.count("3") == 1 + tile_count
    assert "11" in seen_layouts


def test_early_secret_hit_cancels_slow_workers_immediately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _large_png(6000, 6000)
    lock = threading.Lock()
    spawn_count = 0
    all_spawned = threading.Event()
    procs: list[tuple[int, _FakeProc]] = []

    def fake_popen(_args: list[str], **_: Any) -> _FakeProc:
        nonlocal spawn_count
        with lock:
            idx = spawn_count
            spawn_count += 1
        ignore_term = idx == 2  # verify SIGTERM -> SIGKILL escalation too

        def comm(_png: bytes | None, _timeout: float | None) -> tuple[bytes, bytes]:
            if idx == 0:
                all_spawned.wait(1.0)
                time.sleep(0.05)
                return (b"sk-test-abcdefghijklmnopqrstuvwx0123", b"")
            proc.stopped.wait(30)
            return (b"", b"")

        proc = _FakeProc(comm, ignore_terminate=ignore_term)
        with lock:
            procs.append((idx, proc))
            if len(procs) == 4:
                all_spawned.set()
        return proc

    monkeypatch.setattr(picture_secrets.subprocess, "Popen", fake_popen)
    start = time.monotonic()
    with (
        picture_secrets.screen_pictures(),
        pytest.raises(picture_secrets.PictureSecretError),
    ):
        picture_secrets.check_picture(data)
    elapsed = time.monotonic() - start
    assert elapsed < 1.0
    assert len(procs) == 4
    assert all(p.waited for _, p in procs)
    slow_procs = [p for idx, p in procs if idx != 0]
    assert len(slow_procs) == 3
    assert all(p.terminated or p.killed for p in slow_procs)
    assert any(p.killed for p in slow_procs)


def test_later_credential_outweighs_tile_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    # Force separate completion batches so the timeout is observed first.
    monkeypatch.setattr(picture_secrets, "_WORKERS", 1)
    monkeypatch.setattr(
        picture_secrets, "_jobs", lambda _: iter([(b"first", "3"), (b"second", "3")])
    )

    def read_tile(png: bytes, layout: str, **_: Any) -> str:
        if png == b"first":
            raise picture_secrets.PictureScreenError("local picture check failed (TimeoutExpired)")
        return SECRET_LINES[-1]

    monkeypatch.setattr(picture_secrets, "_local_text", read_tile)
    with picture_secrets.screen_pictures(), pytest.raises(picture_secrets.PictureSecretError):
        picture_secrets.check_picture(b"picture")


@pytest.mark.parametrize("mode", ["timeout", "nonzero"])
def test_single_tile_failure_still_fails_closed(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    data = _large_png(6000, 6000)
    lock = threading.Lock()
    spawn_count = 0
    failing_proc: _FakeProc | None = None

    def fake_popen(_args: list[str], **_: Any) -> _FakeProc:
        nonlocal spawn_count, failing_proc
        with lock:
            idx = spawn_count
            spawn_count += 1

        def comm(_png: bytes | None, _timeout: float | None) -> tuple[bytes, bytes]:
            if idx == 3:
                if mode == "timeout":
                    if not proc.killed:
                        raise subprocess.TimeoutExpired("tesseract", 60)
                    return (b"", b"")
                proc.returncode = 1
                return (b"", b"boom")
            return (b"Status: Approved", b"")

        proc = _FakeProc(comm)
        if idx == 3:
            failing_proc = proc
        return proc

    monkeypatch.setattr(picture_secrets.subprocess, "Popen", fake_popen)
    with (
        picture_secrets.screen_pictures(),
        pytest.raises(picture_secrets.PictureScreenError),
    ):
        picture_secrets.check_picture(data)
    assert failing_proc is not None and failing_proc.waited
    if mode == "timeout":
        assert failing_proc.killed


def test_corrupt_or_bomb_image_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    def should_not_run(*_: Any, **__: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("tesseract must not run on invalid images")

    monkeypatch.setattr(picture_secrets.subprocess, "Popen", should_not_run)
    with (
        picture_secrets.screen_pictures(),
        pytest.raises(picture_secrets.PictureScreenError),
    ):
        picture_secrets.check_picture(b"not an image")

    out = io.BytesIO()
    Image.new("RGB", (200, 200), "white").save(out, format="PNG")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    with (
        picture_secrets.screen_pictures(),
        pytest.raises(picture_secrets.PictureScreenError),
    ):
        picture_secrets.check_picture(out.getvalue())
    assert not called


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
