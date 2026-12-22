import pytest

from agencovery.engine.payload_policy import PayloadPolicy
from agencovery.model import AgencoveryError, ErrorCode
from agencovery.redact.rules import REDACTED, RuleRedactor, SecretRef


class G2R2Tests:
    def test_direct_and_adapter(self) -> None:
        # Sample: Send fake token CANARY17 in a nested request and result through both routes. Check
        # zero matches in storage, errors and logs.
        redactor = RuleRedactor(known=frozenset({"CANARY17"}))
        policy = PayloadPolicy(
            redactor=redactor,
            approved_replay_fields={"order": frozenset({"order_id", "qty"})},
        )
        req = {
            "order_id": "O417",
            "qty": 1,
            "auth": SecretRef("broker-key"),
            "nested": {"headers": {"authorization": "Bearer CANARY17"}, "note": "CANARY17"},
        }
        safe_req = policy.minimize_request(req, operation_kind="order")
        assert "CANARY17" not in repr(safe_req.to_dict())
        assert safe_req.secret_refs == ("broker-key",)
        assert safe_req.replay_fields == {"order_id": "O417", "qty": 1}
        assert "$.nested.headers.authorization" in safe_req.redacted_paths

        safe_res = policy.minimize_result({"status": "ok", "echo": "token=CANARY17"})
        assert "CANARY17" not in repr(safe_res.to_dict())
        assert "CANARY17" not in policy.redact_error_text("upstream failed: CANARY17")

    def test_reconcile_redaction(self) -> None:
        # Sample: Return CANARY17 from a probe and a manual resolution. Check only safe fields in
        # both receipts.
        policy = PayloadPolicy(redactor=RuleRedactor(known=frozenset({"CANARY17"})))
        probe = policy.minimize_result({"status": "FOUND", "raw": "CANARY17", "order_id": "O417"})
        manual = policy.minimize_result({"decision": "HAPPENED", "note": "Bearer CANARY17"})
        assert "CANARY17" not in repr(probe.to_dict())
        assert "CANARY17" not in repr(manual.to_dict())
        assert probe.redacted_body["order_id"] == "O417"
        assert REDACTED in str(manual.redacted_body["note"])

    def test_reject_unsafe_input(self) -> None:
        # Sample: Give an unclassifiable sensitive request to the runner. Check zero payload writes
        # and zero calls.
        policy = PayloadPolicy(
            approved_replay_fields={"order": frozenset({"token", "order_id"})},
            required_replay_fields={"order": frozenset({"token"})},
        )
        # Raw unclassifiable object rejected before dispatch.
        with pytest.raises(AgencoveryError) as exc:
            policy.minimize_request({"blob": object()})
        assert exc.value.code is ErrorCode.UNSAFE_PAYLOAD

        # Required replay field that gets redacted cannot be silently retained as placeholder.
        with pytest.raises(AgencoveryError) as exc2:
            policy.minimize_request(
                {"order_id": "O417", "token": "secret-val"}, operation_kind="order"
            )
        assert exc2.value.code is ErrorCode.UNSAFE_PAYLOAD

    def test_replay_identity(self) -> None:
        # Sample: Use one operation ID for quantity 1 and then 2. Check a conflict even if the
        # display fields are masked.
        policy = PayloadPolicy(
            redactor=RuleRedactor(known=frozenset({"secret-a", "secret-b"})),
            approved_replay_fields={"order": frozenset({"order_id"})},
        )
        p1 = policy.minimize_request(
            {"order_id": "O417", "qty": 1, "note": "secret-a"}, operation_kind="order"
        )
        p2 = policy.minimize_request(
            {"order_id": "O417", "qty": 2, "note": "secret-b"}, operation_kind="order"
        )
        # Display fields may look similar while business identity MUST differ.
        assert p1.identity_digest != p2.identity_digest
        assert policy.check_replay_safe(p1) == {"order_id": "O417"}

        # Placeholder reconstruction must be refused.
        masked = policy.minimize_request(
            {"order_id": "O417", "note": "secret-a"},
            operation_kind="order",
        )
        bad = type(masked)(
            identity_digest=masked.identity_digest,
            display_digest=masked.display_digest,
            redacted_body=masked.redacted_body,
            replay_fields={"note": REDACTED},
        )
        with pytest.raises(AgencoveryError) as exc:
            policy.check_replay_safe(bad)
        assert exc.value.code is ErrorCode.UNSAFE_PAYLOAD
