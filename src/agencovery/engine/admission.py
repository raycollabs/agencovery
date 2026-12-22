from dataclasses import dataclass
from typing import Protocol

from agencovery.model import AgencoveryError, EffectClass, ErrorCode


@dataclass(frozen=True)
class ClaimRequest:
    worker: str
    code_revisions: tuple[str, ...]
    lease_seconds: int
    tenant: str = ""


@dataclass(frozen=True)
class EffectRequest:
    run_id: str
    effect_key: str
    safety_class: EffectClass
    request_digest: str
    reserve_micro_usd: int


class AdmissionHook(Protocol):
    def before_claim(self, request: ClaimRequest) -> bool: ...

    def before_effect(self, request: EffectRequest) -> bool: ...


def admit_claim(hook: AdmissionHook | None, request: ClaimRequest) -> None:
    # Sample: Hook refuses worker W2. Raise PERMISSION_DENIED. Run R-TRADE-0042 stays PENDING.
    if hook is None:
        return
    try:
        allowed = hook.before_claim(request) is True
    except Exception as error:
        raise AgencoveryError(
            ErrorCode.PERMISSION_DENIED, f"admission hook raised {type(error).__name__}"
        ) from None
    if not allowed:
        raise AgencoveryError(ErrorCode.PERMISSION_DENIED, "admission refused claim")


def admit_effect(hook: AdmissionHook | None, request: EffectRequest) -> None:
    # Sample: Hook refuses lot-1 of B-77. Raise PERMISSION_DENIED. The log has no intent.
    if hook is None:
        return
    try:
        allowed = hook.before_effect(request) is True
    except Exception as error:
        raise AgencoveryError(
            ErrorCode.PERMISSION_DENIED, f"admission hook raised {type(error).__name__}"
        ) from None
    if not allowed:
        raise AgencoveryError(ErrorCode.PERMISSION_DENIED, "admission refused effect")
