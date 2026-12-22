import json
from pathlib import Path

import pytest

from agencovery.model import (
    AgencoveryError,
    ClaimScope,
    ErrorCode,
    RecoveryAssessment,
    require_tenant,
)

FIXTURE = Path(__file__).parent / "fixtures" / "recovery_contracts.json"


def test_shared_recovery_contract_fixtures_roundtrip() -> None:
    # Sample: Load frozen O417 contract fixtures and round-trip ClaimScope and RecoveryAssessment.
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    scope = ClaimScope.from_dict(data["claimScope"])
    assert scope.allows("T-ACME")
    assert not scope.allows("T-OTHER")
    assert scope.to_dict() == data["claimScope"]

    for name, raw in data["assessments"].items():
        parsed = RecoveryAssessment.from_dict(raw)
        assert parsed.to_dict() == raw, name


def test_claim_scope_fails_closed() -> None:
    with pytest.raises(AgencoveryError) as exc:
        ClaimScope(tenants=frozenset())
    assert exc.value.code is ErrorCode.TENANT_SCOPE_REQUIRED

    with pytest.raises(AgencoveryError) as exc2:
        require_tenant("   ")
    assert exc2.value.code is ErrorCode.TENANT_SCOPE_REQUIRED

    scope = ClaimScope.single("T-ACME")
    with pytest.raises(AgencoveryError) as exc3:
        scope.check_returned("T-BETA")
    assert exc3.value.code is ErrorCode.TENANT_MISMATCH


def test_recovery_assessment_rejects_sensitive_fields() -> None:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    bad = dict(data["assessments"]["uncertainExternalAction"])
    bad["rawRequest"] = {"token": "CANARY17"}
    with pytest.raises(AgencoveryError) as exc:
        RecoveryAssessment.from_dict(bad)
    assert exc.value.code is ErrorCode.UNSAFE_PAYLOAD
