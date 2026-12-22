from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class ScriptedTarget:
    # Independent persisted target outside worker transactions.
    ledger_path: Path
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _load(self) -> dict[str, Any]:
        if not self.ledger_path.exists():
            return {"attempts": 0, "accepted": 0, "ops": {}}
        data: dict[str, Any] = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        return data

    def _save(self, state: dict[str, Any]) -> None:
        tmp = self.ledger_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
        tmp.replace(self.ledger_path)

    def attempt_accept(self, op_key: str, *, fail_after_accept: bool = False) -> dict[str, Any]:
        with self._lock:
            state = self._load()
            state["attempts"] += 1
            if op_key not in state["ops"]:
                state["accepted"] += 1
                state["ops"][op_key] = {"status": "accepted", "op_key": op_key}
            self._save(state)
            res = dict(state["ops"][op_key])
        if fail_after_accept:
            raise TimeoutError("connection dropped after target acceptance")
        return res

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._load()
