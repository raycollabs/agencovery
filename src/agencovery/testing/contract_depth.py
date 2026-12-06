from __future__ import annotations

from typing import Any

from agencovery.model import sha256_hex
from agencovery.testing.harness import ClaimResult, ContractError, StoreHarness

RUN = "R-TRADE-0042"
TENANT = "T-ACME"
REV = "rev-a1"
MAX_LEVELS = 64
TOP_LEVEL = 66


def ensure(condition: bool) -> None:
    if not condition:
        raise AssertionError("contract check failed")


def present(value: ClaimResult | None) -> ClaimResult:
    if value is None:
        raise AssertionError("contract check failed: no claim")
    return value


def refusal(action: Any) -> ContractError | None:
    # Sample: Call a store action that fails with BAD_ARGUMENT. Return the error.
    try:
        action()
    except ContractError as error:
        return error
    return None


def state_of_store(h: StoreHarness) -> int:
    # Sample: Read the purge audit count of the store. Get 0 for an empty store.
    return h.purge_audit_count()


def new_run(h: StoreHarness) -> None:
    # Sample: Create R-TRADE-0042 for T-ACME with code revision rev-a1.
    h.create_run(RUN, TENANT, REV)


class DeepDict(dict[str, Any]):
    pass


def nested(levels: int, factory: type[dict[str, Any]] = dict) -> dict[str, Any]:
    # Sample: Build a body of 3 levels. Get {"lot": {"lot": {"booking": "B-77"}}}.
    body: dict[str, Any] = factory(booking="B-77")
    for _ in range(levels - 1):
        body = factory(lot=body)
    return body


class DepthCase:
    def __init__(self, label: str, kind: str | None, recovering: bool) -> None:
        self.label = label
        self.kind = kind
        self.recovering = recovering

    def prepare(self, h: StoreHarness) -> ClaimResult:
        # Sample: Create R-TRADE-0042 for T-ACME. For RESUMED, expire W1 and claim with W2.
        new_run(h)
        first = present(h.claim("W1", [REV]))
        if not self.recovering:
            return first
        h.advance_clock(31)
        h.sweep()
        return present(h.claim("W2", [REV]))

    def code(self, h: StoreHarness, claim: ClaimResult, body: dict[str, Any]) -> str:
        # Sample: Append a body of 65 levels to R-TRADE-0042. Get BAD_ARGUMENT. Append 64. Get OK.
        error = refusal(lambda: self.call(h, claim, body))
        return "OK" if error is None else error.code

    def call(self, h: StoreHarness, claim: ClaimResult, body: dict[str, Any]) -> None:
        # Sample: Append a note or an engine event with a body of 65 levels. Get BAD_ARGUMENT.
        if self.kind is None:
            h.append_note(RUN, claim.generation, body)
        else:
            h.append_engine_event(RUN, claim.generation, self.kind, body)


CASES = [
    DepthCase("append_note", None, False),
    DepthCase("append_engine_event RESTORED", "RESTORED", False),
    DepthCase("append_engine_event RESTORE_FAILED", "RESTORE_FAILED", False),
    DepthCase("append_engine_event RESUMED", "RESUMED", True),
]


def state_of(h: StoreHarness) -> tuple[Any, ...]:
    # Sample: Read run row, events, effects and purge count of R-TRADE-0042.
    return (h.run_info(RUN), h.events(RUN), h.read_effects(RUN), h.purge_audit_count())


class DepthContract:
    harness: StoreHarness

    def _outcome(self, case: DepthCase, levels: int, factory: type[dict[str, Any]] = dict) -> str:
        # Sample: Append a body of 64 levels to T-ACME run R-TRADE-0042. Get OK.
        h = self.harness
        h.reset()
        claim = case.prepare(h)
        return case.code(h, claim, nested(levels, factory))

    def test_body_depth_1_to_64_accepted_65_and_66_refused(self) -> None:
        # Sample: Append a body of levels 1 to 66 to a note and 3 engine kinds. Only 65, 66 refuse.
        failures: list[str] = []
        for case in CASES:
            for levels in range(1, TOP_LEVEL + 1):
                expected = "OK" if levels <= MAX_LEVELS else "BAD_ARGUMENT"
                got = self._outcome(case, levels)
                if got != expected:
                    failures.append(f"{case.label} levels={levels}: {got}")
        if failures:
            raise AssertionError(f"contract check failed: {failures[:10]}")

    def test_same_last_accepted_depth_in_every_method(self) -> None:
        # Sample: Find the last accepted depth of the note and 3 engine kinds. Each gives 64.
        last: dict[str, int] = {}
        for case in CASES:
            accepted = [
                n
                for n in (MAX_LEVELS - 1, MAX_LEVELS, MAX_LEVELS + 1)
                if self._outcome(case, n) == "OK"
            ]
            last[case.label] = max(accepted)
        ensure(set(last.values()) == {MAX_LEVELS})

    def test_refused_deep_body_changes_nothing_and_retry_gives_same_code(self) -> None:
        # Sample: Append 65 levels to RECOVERING R-TRADE-0042 twice. Get BAD_ARGUMENT, no new event.
        h = self.harness
        for case in CASES:
            for levels in (MAX_LEVELS + 1, TOP_LEVEL):
                h.reset()
                claim = case.prepare(h)
                before = state_of(h)
                body = nested(levels)
                codes = []
                for _ in range(2):
                    codes.append(case.code(h, claim, body))
                    ensure(state_of(h) == before)
                if codes != ["BAD_ARGUMENT", "BAD_ARGUMENT"]:
                    raise AssertionError(f"contract check failed: {case.label} {levels}: {codes}")

    def test_refused_deep_dict_subclass_changes_nothing(self) -> None:
        # Sample: Append a DeepDict of 65 levels to RECOVERING R-TRADE-0042. Run stays RECOVERING.
        h = self.harness
        for case in CASES:
            h.reset()
            claim = case.prepare(h)
            before = state_of(h)
            ensure(case.code(h, claim, nested(MAX_LEVELS + 1, DeepDict)) == "BAD_ARGUMENT")
            ensure(state_of(h) == before)
            ensure(self._outcome(case, MAX_LEVELS, DeepDict) == "OK")

    def test_resumed_with_64_levels_passes_and_65_keeps_recovering(self) -> None:
        # Sample: RESUMED with body B-77, S-TRADE-CASH, T-ACME, U-ANA at 64 levels moves to RUNNING.
        h = self.harness
        case = CASES[3]
        claim = case.prepare(h)
        ensure(h.run_state(RUN) == "RECOVERING")
        count = len(h.events(RUN))
        ensure(case.code(h, claim, {"deep": nested(MAX_LEVELS)}) == "BAD_ARGUMENT")
        ensure(h.run_state(RUN) == "RECOVERING" and len(h.events(RUN)) == count)
        base: dict[str, Any] = {
            "booking": "B-77",
            "sleeve": "S-TRADE-CASH",
            "tenant": "T-ACME",
            "user": "U-ANA",
        }
        base = {**base, "lot": nested(MAX_LEVELS - 1)}
        case.call(h, claim, base)
        ensure(h.run_state(RUN) == "RUNNING" and len(h.events(RUN)) == count + 1)
        ensure(h.verify_chain(RUN) is None)


class PayloadDigestContract:
    harness: StoreHarness

    def test_get_payload_bad_digest_text_names_argument_not_value(self) -> None:
        # Sample: Get "abc" and 64 upper case characters as T-ACME. Get BAD_DIGEST, detail digest.
        h = self.harness
        before = state_of_store(h)
        for value in ("abc", "SECRETQ9abc", "A" * 64, "a" * 65):
            code, detail = h.raw_call("get_payload", {"digest": value, "tenant": TENANT})
            ensure(code == "BAD_DIGEST")
            ensure(detail == "digest")
            ensure(value not in detail)
        ensure(state_of_store(h) == before)

    def test_get_payload_valid_unknown_digest_gives_not_found(self) -> None:
        # Sample: Get the digest of the text "DR-7" as T-ACME with no payload. Get NOT_FOUND.
        h = self.harness
        unknown = sha256_hex(b"DR-7")
        code, _ = h.raw_call("get_payload", {"digest": unknown, "tenant": TENANT})
        ensure(code == "NOT_FOUND")

    def test_get_payload_non_text_digest_gives_bad_argument(self) -> None:
        # Sample: Get the digest 7, b"abc", None and [] as T-ACME. Get BAD_ARGUMENT for each.
        h = self.harness
        bad: list[Any] = [7, b"abc", None, [], 1.5]
        for value in bad:
            code, _ = h.raw_call("get_payload", {"digest": value, "tenant": TENANT})
            ensure(code == "BAD_ARGUMENT")
