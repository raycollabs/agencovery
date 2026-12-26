"""Model replies from a fixed list. No network import."""

from __future__ import annotations

import random


class ScriptedModel:
    def __init__(self, replies: list[str], seed: int, profile: str, delay_ms: int = 10) -> None:
        # Sample: Seed 7 and profile "fixed". Two runs return the same replies and the same delays.
        if profile not in {"fixed", "seeded"}:
            raise ValueError("profile")
        if not replies:
            raise ValueError("replies")
        self._replies = tuple(replies)
        self._seed = seed
        self._profile = profile
        self._delay_ms = delay_ms

    def run(self, turns: int) -> list[tuple[str, int]]:
        # Sample: Seed 7. Turn 1 is lot-1. Turn 2 is lot-2. A second run matches.
        rng = random.Random(self._seed)  # noqa: S311
        out: list[tuple[str, int]] = []
        for index in range(turns):
            reply = self._replies[index % len(self._replies)]
            delay = self._delay_ms if self._profile == "fixed" else rng.randrange(0, 1000)
            out.append((reply, delay))
        return out
