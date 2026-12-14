"""Local optical text extraction for untrusted message attachments."""

from __future__ import annotations

import io
import subprocess

from PIL import Image, ImageSequence


class LocalImageReadError(ValueError):
    """An image could not be screened locally."""


def local_image_text(data: bytes) -> str:
    """Read each frame in memory, without sending the image to a provider."""
    output = []
    try:
        with Image.open(io.BytesIO(data)) as image:
            frame_count = getattr(image, "n_frames", 1)
            if (
                frame_count > 32
                or image.width * image.height * frame_count > 25_000_000
            ):
                raise LocalImageReadError("image exceeds local screening limit")
            for frame in ImageSequence.Iterator(image):
                rgba = frame.convert("RGBA")
                background = Image.new("RGB", frame.size, "white")
                background.paste(rgba, mask=rgba.getchannel("A"))
                png = io.BytesIO()
                background.save(png, format="PNG")
                result = subprocess.run(
                    ["tesseract", "stdin", "stdout", "-l", "eng+chi_sim"],
                    input=png.getvalue(),
                    capture_output=True,
                    check=True,
                    timeout=20,
                )
                output.append(result.stdout.decode("utf-8"))
    except (
        OSError,
        ValueError,
        subprocess.SubprocessError,
        Image.DecompressionBombError,
    ) as exc:
        raise LocalImageReadError("local image screening failed") from exc
    return "\n".join(output)
