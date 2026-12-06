from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

BASE = datetime(2026, 12, 4, 10, 0, 0, tzinfo=UTC)
RETRIES = 200


class FileClock:
    def __init__(self, path: str | Path) -> None:
        # Sample: Advance 3 s in one process. Read 10:00:03 in another process.
        self._path = Path(path)
        if not self._path.exists():
            self._write(0)

    def __call__(self) -> datetime:
        return BASE + timedelta(seconds=self._read())

    def advance(self, seconds: int) -> None:
        # Sample: Advance 3 s two times. The offset is 6 s.
        self._write(self._read() + seconds)

    def _read(self) -> int:
        # Sample: A writer replaces the file during the read. Retry. Get the old or the new offset.
        for _ in range(RETRIES):
            try:
                return int(self._path.read_text(encoding="ascii"))
            except (OSError, ValueError):
                time.sleep(0.001)
        raise OSError("clock file")

    def _write(self, offset: int) -> None:
        # Sample: Write offset 3. The file holds "3". No half-written file is visible.
        temporary = self._path.with_name(self._path.name + f".{os.getpid()}.tmp")
        temporary.write_text(str(offset), encoding="ascii")
        for _ in range(RETRIES):
            try:
                os.replace(temporary, self._path)
                return
            except PermissionError:
                time.sleep(0.001)
        raise OSError("clock file")
