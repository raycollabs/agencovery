from __future__ import annotations

import os
import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

WAIT_SECONDS = 60.0


class FaultPoint(StrEnum):
    BEFORE_INTENT = "BEFORE_INTENT"
    AFTER_INTENT = "AFTER_INTENT"
    AFTER_EFFECT_BEFORE_RECEIPT = "AFTER_EFFECT_BEFORE_RECEIPT"
    AFTER_RECEIPT = "AFTER_RECEIPT"
    DURING_SNAPSHOT_SAVE = "DURING_SNAPSHOT_SAVE"
    AFTER_SNAPSHOT_BEFORE_CHECKPOINT = "AFTER_SNAPSHOT_BEFORE_CHECKPOINT"
    AFTER_CHECKPOINT = "AFTER_CHECKPOINT"
    DURING_RESTORE = "DURING_RESTORE"
    DURING_HEARTBEAT = "DURING_HEARTBEAT"


@dataclass(frozen=True)
class FaultPlan:
    point: FaultPoint
    hit: int = 0


class Trigger:
    def __init__(self, plan: FaultPlan | None, marker: Path) -> None:
        # Sample: Plan AFTER_RECEIPT hit 1. The second receipt writes the marker and waits.
        self.plan = plan
        self.marker = marker
        self.counts: dict[FaultPoint, int] = {}

    def hit(self, point: FaultPoint) -> None:
        # Sample: Reach BEFORE_INTENT 3 times with plan hit 2. The third time writes the marker.
        # Sample: The parent writes the file marker.release. The wait ends. The worker goes on.
        seen = self.counts.get(point, 0)
        self.counts[point] = seen + 1
        if self.plan is None or self.plan.point != point or self.plan.hit != seen:
            return
        temporary = self.marker.with_name(self.marker.name + ".tmp")
        temporary.write_text(point.value, encoding="ascii")
        temporary.replace(self.marker)
        deadline = time.monotonic() + WAIT_SECONDS
        release = self.marker.with_name(self.marker.name + ".release")
        while time.monotonic() < deadline:
            if release.exists():
                return
            time.sleep(0.005)
        os._exit(3)


class FaultStore:
    def __init__(self, inner: Any, trigger: Trigger) -> None:
        # Sample: Wrap a store. write_intent reaches BEFORE_INTENT, the store, then AFTER_INTENT.
        self._inner = inner
        self._trigger = trigger

    def __getattr__(self, name: str) -> Any:
        target = getattr(self._inner, name)
        before, after = _HOOKS.get(name, (None, None))
        if before is None and after is None:
            return target

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if before is not None:
                self._trigger.hit(before)
            result = target(*args, **kwargs)
            if after is not None:
                self._trigger.hit(after)
            return result

        return wrapper


_HOOKS: dict[str, tuple[FaultPoint | None, FaultPoint | None]] = {
    "write_intent": (FaultPoint.BEFORE_INTENT, FaultPoint.AFTER_INTENT),
    "write_receipt": (None, FaultPoint.AFTER_RECEIPT),
    "checkpoint": (FaultPoint.AFTER_SNAPSHOT_BEFORE_CHECKPOINT, FaultPoint.AFTER_CHECKPOINT),
    "heartbeat": (FaultPoint.DURING_HEARTBEAT, None),
}


class FaultBlobStore:
    def __init__(self, inner: Any, trigger: Trigger) -> None:
        # Sample: Wrap a blob store. put reaches DURING_SNAPSHOT_SAVE before the bytes are stored.
        self._inner = inner
        self._trigger = trigger

    def put(self, data: bytes) -> str:
        self._trigger.hit(FaultPoint.DURING_SNAPSHOT_SAVE)
        digest: str = self._inner.put(data)
        return digest

    def get(self, digest: str) -> bytes:
        data: bytes = self._inner.get(digest)
        return data

    def exists(self, digest: str) -> bool:
        found: bool = self._inner.exists(digest)
        return found

    def delete(self, digest: str, actor: str, reason: str) -> None:
        self._inner.delete(digest, actor, reason)


class FaultSnapshotter:
    def __init__(self, inner: Any, trigger: Trigger) -> None:
        # Sample: Wrap a snapshotter. restore reaches DURING_RESTORE before it unpacks the blob.
        self._inner = inner
        self._trigger = trigger

    def save(self, path: Path) -> tuple[str, str]:
        saved: tuple[str, str] = self._inner.save(path)
        return saved

    def restore(self, blob_digest: str, target: Path) -> str:
        self._trigger.hit(FaultPoint.DURING_RESTORE)
        digest: str = self._inner.restore(blob_digest, target)
        return digest


def effect_hook(trigger: Trigger, call: Any) -> Any:
    # Sample: Wrap a broker call. After the broker books lot-1, reach AFTER_EFFECT_BEFORE_RECEIPT.
    def wrapped(key: str) -> Any:
        result = call(key)
        trigger.hit(FaultPoint.AFTER_EFFECT_BEFORE_RECEIPT)
        return result

    return wrapped
