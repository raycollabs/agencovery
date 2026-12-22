from __future__ import annotations

from typing import Any

from agencovery.model import digest_of
from agencovery.testing.harness import StoreHarness

TENANT = "T-ACME"
RUN = "R-TRADE-0042"
REV = "rev-a1"
LONE = chr(0xD800)

D = digest_of({"sample": "B-77"})
LOT = "lot-1"

BAD_BY_TAG: dict[str, list[Any]] = {
    "T": [None, 1.5, True, [], {}, LONE, 2**70],
    "TN": [1.5, True, [], {}, LONE, 2**70],
    "D": [None, 1.5, True, [], {}, LONE, 2**70],
    "DN": [1.5, True, [], {}, LONE, 2**70],
    "I": [None, 1.5, True, [], {}, LONE, 2**70],
    "IN": [1.5, True, [], {}, LONE, 2**70],
    "M": [None, 1.5, True, [], LONE, 2**70],
    "MN": [1.5, True, [], LONE, 2**70],
    "E": [None, 1.5, True, [], {}, LONE, 2**70],
    "EN": [1.5, True, [], {}, LONE, 2**70],
    "L": [None, 1.5, True, [], {}, LONE, 2**70],
    "B": [None, 1.5, True, [], {}, LONE, 2**70],
}

RUN_ARGS: dict[str, Any] = {"run_id": (RUN, "T"), "tenant": (TENANT, "T")}
FENCED_ARGS: dict[str, Any] = {**RUN_ARGS, "generation": (1, "I")}
EFFECT_ARGS: dict[str, Any] = {**FENCED_ARGS, "effect_key": (LOT, "D"), "attempt": (1, "I")}

METHODS: dict[str, dict[str, Any]] = {
    "create_run": {
        "tenant": (TENANT, "T"),
        "request_key": ("trade-0099", "T"),
        "spec_digest": (D, "D"),
        "pins": ({"model": "scripted-1"}, "M"),
        "code_revision": ("rev-a1", "T"),
        "max_micro_usd": (100_000, "I"),
        "requester": ("U-ANA", "T"),
        "principal": ("A-BOOKER", "T"),
        "recovery_policy": ("ON", "E"),
        "max_resumes": (3, "I"),
    },
    "get_run": RUN_ARGS,
    "claim": {
        "tenant": (TENANT, "T"),
        "worker": ("W9", "T"),
        "code_revisions": (["rev-a1"], "L"),
        "lease_seconds": (30, "I"),
    },
    "heartbeat": {**FENCED_ARGS, "lease_seconds": (30, "I")},
    "write_intent": {
        **EFFECT_ARGS,
        "safety_class": ("EXTERNAL_UNSAFE", "E"),
        "request_digest": (D, "D"),
        "request_payload_digest": (None, "DN"),
        "reserve_micro_usd": (0, "I"),
    },
    "write_receipt": {
        **EFFECT_ARGS,
        "outcome": ("OK", "E"),
        "error_class": (None, "TN"),
        "result_digest": (D, "DN"),
        "result_payload_digest": (None, "DN"),
        "charge_micro_usd": (0, "I"),
        "usage": (None, "MN"),
    },
    "write_resolved": {
        **EFFECT_ARGS,
        "decision": ("NOT_HAPPENED", "E"),
        "actor": ("U-OPS", "T"),
        "evidence_digest": (None, "DN"),
        "result_digest": (None, "DN"),
        "result_payload_digest": (None, "DN"),
    },
    "append_note": {**FENCED_ARGS, "app_kind": ("stage", "T"), "body": ({"stage": "B"}, "M")},
    "append_engine_event": {**FENCED_ARGS, "kind": ("RESUMED", "E"), "body": ({}, "M")},
    "checkpoint": {
        **FENCED_ARGS,
        "state_digest": (D, "D"),
        "state_payload_digest": (D, "D"),
        "blob_digest": (None, "DN"),
        "workspace_digest": (None, "DN"),
        "pins_digest": (D, "D"),
    },
    "end": {**FENCED_ARGS, "state": ("SUCCEEDED", "E"), "code": (None, "EN")},
    "read_events": {**RUN_ARGS, "after_seq": (0, "I")},
    "latest_checkpoint": RUN_ARGS,
    "read_effects": RUN_ARGS,
    "verify_chain": RUN_ARGS,
    "request_cancel": {**RUN_ARGS, "actor": ("U-OPS", "T")},
    "mark_review": {
        **FENCED_ARGS,
        "effect_key": (LOT, "D"),
        "code": ("EFFECT_OUTCOME_UNKNOWN", "E"),
    },
    "resolve_review": {
        **RUN_ARGS,
        "effect_key": (LOT, "D"),
        "decision": ("CONTINUE", "E"),
        "actor": ("U-OPS", "T"),
        "evidence_digest": (None, "DN"),
        "result_digest": (None, "DN"),
        "result_payload_digest": (None, "DN"),
        "stop_state": ("FAILED", "E"),
        "review_seq": (None, "IN"),
    },
    "put_payload": {"tenant": (TENANT, "T"), "data": (b"DR-7: Cash trades settle T+1.", "B")},
    "get_payload": {"digest": (D, "D"), "tenant": (TENANT, "T")},
    "purge_payloads": {**RUN_ARGS, "actor": ("U-OPS", "T"), "reason": ("retention", "T")},
}


class TypeContract:
    harness: StoreHarness

    def _snapshot(self) -> tuple[Any, ...]:
        # Sample: Read run info, events and effects of R-TRADE-0042 and the events of the 2nd run.
        h = self.harness
        return (h.run_info(RUN), h.events(RUN), h.read_effects(RUN), h.events("R-TRADE-0043"))

    def _prepare(self) -> None:
        h = self.harness
        h.create_run(RUN, TENANT, REV)
        first = h.claim("W1", [REV])
        if first is None:
            raise AssertionError("contract check failed: no claim")
        h.write_intent(RUN, first.generation, LOT, "EXTERNAL_UNSAFE", 0)
        h.mark_review(RUN, first.generation, LOT, "EFFECT_OUTCOME_UNKNOWN")
        h.create_run("R-TRADE-0043", TENANT, REV)

    def test_wrong_type_argument_gives_bad_argument_not_raw_error(self) -> None:
        # Sample: Call 21 RunStore methods with None, 1.5, True, [], {}, 2**70 and a lone surrogate.
        h = self.harness
        self._prepare()
        before = self._snapshot()
        failures: list[str] = []
        calls = 0
        for name, spec in METHODS.items():
            base = {key: value for key, (value, _) in spec.items()}
            for key, (_, tag) in spec.items():
                for bad in BAD_BY_TAG[tag]:
                    calls += 1
                    code, detail = h.raw_call(name, {**base, key: bad})
                    shown = f"{name}.{key}={bad!r:.20}->{code}"
                    allowed = (
                        {"BAD_ARGUMENT", "TENANT_SCOPE_REQUIRED"}
                        if name == "claim" and key == "tenant"
                        else {"BAD_ARGUMENT"}
                    )
                    if code not in allowed:
                        failures.append(shown)
                    elif isinstance(bad, str | float) and str(bad) in detail and str(bad):
                        failures.append(shown + " detail holds value")
        if failures or calls < 400:
            raise AssertionError(
                f"contract check failed: {len(failures)} of {calls}: {failures[:12]}"
            )
        if self._snapshot() != before:
            raise AssertionError("contract check failed: state changed")


NUL = "W\x00X"
NUL_BODIES: list[dict[str, Any]] = [
    {NUL: 1},
    {"stage": NUL},
    {"lot": {NUL: 1}},
    {"lot": {"booking": NUL}},
    {"lots": ["B-77", NUL]},
]
NUL_MAPPINGS: list[tuple[str, str, Any]] = [
    ("create_run", "pins", {NUL: "scripted-1"}),
    ("create_run", "pins", {"model": NUL}),
    ("write_receipt", "usage", {NUL: 1}),
    *[("append_note", "body", body) for body in NUL_BODIES],
    *[("append_engine_event", "body", body) for body in NUL_BODIES],
]


class NulContract:
    harness: StoreHarness

    def _snapshot(self) -> tuple[Any, ...]:
        # Sample: Read run info, events and effects of R-TRADE-0042 and the events of the 2nd run.
        h = self.harness
        return (h.run_info(RUN), h.events(RUN), h.read_effects(RUN), h.events("R-TRADE-0043"))

    def _prepare(self) -> None:
        # Sample: R-TRADE-0042 waits for review of lot-1. R-TRADE-0043 is PENDING.
        h = self.harness
        h.create_run(RUN, TENANT, REV)
        first = h.claim("W1", [REV])
        if first is None:
            raise AssertionError("contract check failed: no claim")
        h.write_intent(RUN, first.generation, LOT, "EXTERNAL_UNSAFE", 0)
        h.mark_review(RUN, first.generation, LOT, "EFFECT_OUTCOME_UNKNOWN")
        h.create_run("R-TRADE-0043", TENANT, REV)

    def _refused(self, name: str, args: dict[str, Any], label: str, failures: list[str]) -> None:
        # Sample: Call a method with the text W, NUL and X. Get BAD_ARGUMENT, no value in detail.
        h = self.harness
        before = self._snapshot()
        code, detail = h.raw_call(name, args)
        if code != "BAD_ARGUMENT":
            failures.append(f"{label}->{code}")
        elif NUL in detail or "\x00" in detail:
            failures.append(f"{label} detail holds value")
        if self._snapshot() != before:
            failures.append(f"{label} state changed")

    def test_nul_in_text_argument_gives_bad_argument_and_no_change(self) -> None:
        # Sample: Send "W", NUL and "X" as T-ACME, U-OPS or lot-1. Get BAD_ARGUMENT. State stays.
        self._prepare()
        failures: list[str] = []
        calls = 0
        for name, spec in METHODS.items():
            base = {key: value for key, (value, _) in spec.items()}
            for key, (_, tag) in spec.items():
                if tag in ("T", "TN", "D", "DN", "E", "EN"):
                    calls += 1
                    self._refused(name, {**base, key: NUL}, f"{name}.{key}", failures)
        if failures or calls < 60:
            raise AssertionError(f"contract check failed: {len(failures)} of {calls}: {failures}")

    def test_nul_in_code_revisions_gives_bad_argument_and_no_change(self) -> None:
        # Sample: Claim for rev-a1 and "W", NUL, "X". Get BAD_ARGUMENT. R-TRADE-0043 stays PENDING.
        self._prepare()
        failures: list[str] = []
        base = {key: value for key, (value, _) in METHODS["claim"].items()}
        for revisions in ([NUL], ["rev-a1", NUL]):
            self._refused("claim", {**base, "code_revisions": revisions}, "claim", failures)
        if failures:
            raise AssertionError(f"contract check failed: {failures}")

    def test_nul_in_mapping_key_or_value_gives_bad_argument_and_no_change(self) -> None:
        # Sample: Send pins, usage or a body with a key or value "W", NUL, "X". Get BAD_ARGUMENT.
        self._prepare()
        failures: list[str] = []
        for name, key, value in NUL_MAPPINGS:
            spec = METHODS[name]
            base = {k: v for k, (v, _) in spec.items()}
            self._refused(name, {**base, key: value}, f"{name}.{key}={value!r:.30}", failures)
        if failures:
            raise AssertionError(f"contract check failed: {failures}")

    def test_payload_bytes_with_nul_stay_valid(self) -> None:
        # Sample: Put the bytes "DR-7", NUL, "T+1" for T-ACME. Get the same bytes back.
        h = self.harness
        data = b"DR-7\x00T+1"
        ensure_equal(h.get_payload(TENANT, h.put_payload(TENANT, data)), data)


def ensure_equal(left: Any, right: Any) -> None:
    if left != right:
        raise AssertionError("contract check failed")
