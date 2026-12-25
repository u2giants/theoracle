"""Entity vectors kept on disk, so a restart does not read them all again (#2314).

Loading about 404,000 vectors from the database took 18 minutes or more, and
every release threw them away. They are saved in small parts as they load, on
the volume that survives a release. A part is only ever a copy: one that is
damaged, old or missing is loaded from the database again. It holds ids, types
and numbers, no text.
"""

from __future__ import annotations

import logging
import os
import shutil
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

FORMAT = 1
MIN_FREE_BYTES = 5 * 1024**3
PART_ROWS = 5000
MAX_PARTS = 1000

# id, type, described_at_count, vector
Entry = tuple[str, str, Any, np.ndarray]


def _delete(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("entity vectors: %s stays (%s)", path.name, exc)


class VectorFiles:
    def __init__(self, folder: Path, model: str, dims: int) -> None:
        self.folder = folder
        self.dims = dims
        self.stamp = f"{FORMAT}|{model}|{dims}"

    def load(self) -> Iterator[list[Entry]]:
        """Each readable part's entries, oldest part first."""
        for leftover in self.folder.glob("*.tmp"):
            _delete(leftover)
        for path in sorted(self.folder.glob("*.npz")):
            try:
                entries = self._read(path)
            except Exception as exc:  # noqa: BLE001 - a bad copy only costs a reload
                logger.warning("entity vectors: dropped %s (%s)", path.name, exc)
                _delete(path)
                continue
            yield entries

    def _read(self, path: Path) -> list[Entry]:
        with path.open("rb") as raw, np.load(raw, allow_pickle=False) as part:
            if str(part["stamp"]) != self.stamp:
                raise ValueError("another format or embedding model")
            vectors = part["vectors"]
            if vectors.dtype != np.float16 or vectors.shape[1:] != (self.dims,):
                raise ValueError("unexpected vector shape")
            return [
                (eid, etype, None if version < 0 else version, vector)
                for eid, etype, version, vector in zip(
                    part["ids"].tolist(),
                    part["types"].tolist(),
                    part["versions"].tolist(),
                    vectors,
                    strict=True,
                )
            ]

    def save(self, entries: list[Entry]) -> bool:
        """Write one part, whole or not at all; False when it was not written."""
        if not entries:
            return True
        try:
            self.folder.mkdir(exist_ok=True)
            free = shutil.disk_usage(self.folder).free
            if free < MIN_FREE_BYTES:
                logger.warning("entity vectors: not saved, %d MB free", free >> 20)
                return False
            name = f"{time.time_ns():020d}-{uuid.uuid4().hex[:8]}"
            temporary = self.folder / f"{name}.tmp"
            with temporary.open("wb") as out:
                np.savez(
                    out,
                    stamp=np.array(self.stamp),
                    ids=np.array([e[0] for e in entries]),
                    types=np.array([e[1] for e in entries]),
                    versions=np.array(
                        [-1 if e[2] is None else e[2] for e in entries], dtype=np.int64
                    ),
                    vectors=np.stack([e[3] for e in entries]).astype(np.float16),
                )
            os.replace(temporary, self.folder / f"{name}.npz")
        except OSError as exc:
            logger.warning("entity vectors: not saved (%s)", exc)
            return False
        return True

    def rewrite(self, entries: list[Entry]) -> None:
        """Replace all parts, once most of what they hold is out of date."""
        old = list(self.folder.glob("*.npz"))
        for start in range(0, len(entries), PART_ROWS):
            if not self.save(entries[start : start + PART_ROWS]):
                return
        for path in old:
            _delete(path)

    def part_count(self) -> int:
        return sum(1 for _ in self.folder.glob("*.npz"))

    def clear(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)
