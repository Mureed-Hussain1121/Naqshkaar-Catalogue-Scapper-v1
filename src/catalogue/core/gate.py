"""One run per store at a time, on this computer, and a memory between runs.

Two runs at once ask a store twice as fast as either believes: on 2026-12-19 that spoiled our measurement
of Habitt's limit. The gate is an operating-system lock on a file, so it disappears with the process
that holds it, even after a crash. Next to it stands when we last asked the store and until when it
wants to be left alone; a new run waits for both.

It cannot see another computer: agree in the team who runs a store's scrape.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import IO


class HostGate:
    def __init__(self, folder: Path, host: str):
        self.host = host
        name = re.sub(r"[^a-z0-9.-]", "_", host.casefold())
        self._lock_path, self._state_path = folder / f"{name}.lock", folder / f"{name}.json"
        self._file: IO[bytes] | None = None
        self.state: dict[str, float] = {}

    def acquire(self) -> bool:
        """False when another process is asking this store now."""
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        file = open(self._lock_path, "a+b")  # noqa: SIM115 - held until release()
        try:
            _lock(file)
        except OSError:
            file.close()
            return False
        self._file = file
        try:
            found = json.loads(self._state_path.read_text(encoding="utf-8"))
            self.state = {k: float(v) for k, v in found.items()}
        except (OSError, ValueError, AttributeError, TypeError):
            self.state = {}
        return True

    def remember(self, **values: float) -> None:
        self.state.update(values)
        part = self._state_path.with_suffix(".part")
        part.write_text(json.dumps(self.state), encoding="utf-8")
        os.replace(part, self._state_path)

    def release(self) -> None:
        if self._file is not None:
            _unlock(self._file)
            self._file.close()
            self._file = None


if os.name == "nt":
    import msvcrt

    def _lock(file: IO[bytes]) -> None:
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(file: IO[bytes]) -> None:
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _lock(file: IO[bytes]) -> None:
        fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(file: IO[bytes]) -> None:
        fcntl.flock(file.fileno(), fcntl.LOCK_UN)
