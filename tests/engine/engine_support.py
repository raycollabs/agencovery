from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from agencovery.model import (
    AgencoveryError,
    Claim,
    EffectClass,
    Outcome,
    digest_of,
    effect_key_for,
)
from agencovery.store.memory import MemoryStore

TENANT = "T-ACME"
REV = "rev-a1"
REQUESTER = "U-ANA"
PRINCIPAL = "agent-trade"
CAP = 100_000


class Clock:
    def __init__(self) -> None:
        # Sample: Start at 2026-12-04 10:00:00 UTC. Advance 31 s. Read 10:00:31.
        self.now = datetime(2026, 12, 4, 10, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


@dataclass
class Env:
    store: MemoryStore
    clock: Clock
    run_id: str
    generation: int = 0

    def claim(self, worker: str = "W1", lease: int = 30) -> Claim:
        # Sample: Claim R-TRADE-0042 as W1 for 30 s. Get generation 1 and state RUNNING.
        found = self.store.claim(
            tenant=TENANT, worker=worker, code_revisions=[REV], lease_seconds=lease
        )
        assert found is not None
        self.generation = found.run.generation
        return found

    def key(self, step: str, start: int = 0) -> str:
        return effect_key_for(self.run_id, start, step)

    def intent(
        self, step: str, cls: EffectClass, reserve: int = 0, request: Any = None, start: int = 0
    ) -> str:
        # Sample: Intent for step "lot-1" of class EXTERNAL_IDEMPOTENT. Get the effect key.
        effect_key = self.key(step, start)
        self.store.write_intent(
            self.run_id,
            self.generation,
            tenant=TENANT,
            effect_key=effect_key,
            attempt=1,
            safety_class=cls,
            request_digest=digest_of(request or {"step": step}),
            request_payload_digest=None,
            reserve_micro_usd=reserve,
        )
        return effect_key

    def receipt(self, effect_key: str, result: Any = None, charge: int = 0) -> None:
        self.store.write_receipt(
            self.run_id,
            self.generation,
            tenant=TENANT,
            effect_key=effect_key,
            attempt=1,
            outcome=Outcome.OK,
            error_class=None,
            result_digest=digest_of(result or {"ok": True}),
            result_payload_digest=None,
            charge_micro_usd=charge,
        )

    def state(self) -> str:
        return self.store.get_run(self.run_id, tenant=TENANT).state.value


def make_env(max_resumes: int = 3, cap: int = CAP, recovery: bool = True) -> Env:
    from agencovery.model import RecoveryPolicy

    clock = Clock()
    store = MemoryStore(clock=clock)
    run_id = store.create_run(
        tenant=TENANT,
        request_key="B-77",
        spec_digest=digest_of("S-TRADE-CASH"),
        pins={"model": "m-1"},
        code_revision=REV,
        max_micro_usd=cap,
        requester=REQUESTER,
        principal=PRINCIPAL,
        recovery_policy=RecoveryPolicy.ON if recovery else RecoveryPolicy.OFF,
        max_resumes=max_resumes,
    )
    return Env(store, clock, run_id)


class Flaky:
    def __init__(self, store: MemoryStore) -> None:
        # Sample: Wrap a store. Set fail["write_intent"] to 1 code. The first call raises it.
        self.inner = store
        self.fail: dict[str, list[Any]] = {}
        self.calls: dict[str, int] = {}

    def __getattr__(self, name: str) -> Any:
        target = getattr(self.inner, name)
        if not callable(target):
            return target

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            self.calls[name] = self.calls.get(name, 0) + 1
            if self.fail.get(name):
                raise AgencoveryError(self.fail[name].pop(0), "injected")
            return target(*args, **kwargs)

        return wrapper
