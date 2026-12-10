from __future__ import annotations

import threading
from typing import Any

from agencovery.model import digest_of, sha256_hex
from agencovery.testing.contract_cache import CacheContract
from agencovery.testing.contract_depth import DepthContract, PayloadDigestContract
from agencovery.testing.contract_fork import ForkContract
from agencovery.testing.contract_gate import GateContract
from agencovery.testing.contract_payload import KeyedDigestContract, RetentionContract
from agencovery.testing.contract_types import NulContract, TypeContract
from agencovery.testing.harness import ClaimResult, ContractError, StoreHarness

TENANT = "T-ACME"
RUN = "R-TRADE-0042"
REV = "rev-a1"


def ensure(condition: bool) -> None:
    if not condition:
        raise AssertionError("contract check failed")


def present(value: ClaimResult | None) -> ClaimResult:
    if value is None:
        raise AssertionError("contract check failed: no claim")
    return value


def code_of(action: Any) -> str:
    # Sample: Call a store action that fails with STALE_GENERATION. Return "STALE_GENERATION".
    try:
        action()
    except ContractError as error:
        return error.code
    return "NO_ERROR"


def refusal(action: Any) -> ContractError | None:
    # Sample: Call a store action that fails with RUN_NOT_FOUND. Return the error with its detail.
    try:
        action()
    except ContractError as error:
        return error
    return None


def new_run(h: StoreHarness, **kwargs: Any) -> None:
    # Sample: Create R-TRADE-0042 for T-ACME with code revision rev-a1.
    h.create_run(RUN, TENANT, REV, **kwargs)


def claim_one(h: StoreHarness, worker: str) -> ClaimResult:
    # Sample: Claim with worker W1 for rev-a1. Return the claim with generation 1.
    return present(h.claim(worker, [REV]))


def running(h: StoreHarness) -> ClaimResult:
    # Sample: Create R-TRADE-0042 for T-ACME. W1 claims it. Return generation 1.
    new_run(h)
    return claim_one(h, "W1")


def last_body(h: StoreHarness, kind: str) -> dict[str, Any]:
    # Sample: Read the body of the last EFFECT_RECEIPT of R-TRADE-0042.
    found = [e for e in h.events(RUN) if e["kind"] == kind]
    body: dict[str, Any] = found[-1]["body"]
    return body


BOOKING = {"booking": "B-77"}
LONE = chr(0xD800)


class StateContract:
    harness: StoreHarness

    def test_illegal_transition_refused(self) -> None:
        # Sample: End R-TRADE-0042 as SUCCEEDED. Ask for RUNNING. Check ILLEGAL_TRANSITION.
        h = self.harness
        new_run(h)
        first = claim_one(h, "W1")
        h.end(RUN, first.generation, "SUCCEEDED", None)
        ensure(h.run_state(RUN) == "SUCCEEDED")
        ensure(code_of(lambda: h.claim("W2", [REV])) in {"NO_ERROR"})
        ensure(h.run_state(RUN) == "SUCCEEDED")
        code = code_of(lambda: h.end(RUN, first.generation, "RUNNING", None))
        ensure(code == "ILLEGAL_TRANSITION")

    def test_every_run_ends_in_explicit_state(self) -> None:
        # Sample: Crash W1 with recovery off. Expire the lease. Sweep. Check LOST with a code.
        h = self.harness
        new_run(h, recovery=False)
        claim_one(h, "W1")
        h.advance_clock(31)
        ensure(h.claim("W2", [REV]) is None)
        ensure(h.sweep() == [RUN])
        info = h.run_info(RUN)
        ensure(info["state"] == "LOST")
        ensure(info["end_code"])

    def test_every_run_ends_in_explicit_state_with_recovery_on(self) -> None:
        # Sample: Crash W1 with recovery on. Expire the lease. Sweep. Check PENDING, LEASE_EXPIRED.
        h = self.harness
        new_run(h)
        claim_one(h, "W1")
        h.advance_clock(31)
        ensure(h.sweep() == [RUN])
        info = h.run_info(RUN)
        ensure(info["state"] == "PENDING")
        ensure(info["wait_code"] == "LEASE_EXPIRED")

    def test_sweep_moves_expired_run_to_pending_with_code(self) -> None:
        # Sample: W1 claims at 10:00:00. Sweep at 10:00:31. Check PENDING, LEASE_EXPIRED, count 1.
        h = self.harness
        new_run(h, max_resumes=3)
        first = claim_one(h, "W1")
        h.advance_clock(31)
        h.sweep()
        info = h.run_info(RUN)
        ensure(info["state"] == "PENDING")
        ensure(info["wait_code"] == "LEASE_EXPIRED")
        ensure(info["resume_count"] == 1)
        ensure(h.event_kinds(RUN).count("LEASE_EXPIRED") == 1)
        code = code_of(lambda: h.append_note(RUN, first.generation, {"stage": "BUILD"}))
        ensure(code == "STALE_GENERATION")

    def test_sweep_ends_expired_run_at_resume_limit_failed(self) -> None:
        # Sample: Limit 0. W1 claims. Sweep at 10:00:31. Check FAILED, RESUME_LIMIT, run in result.
        h = self.harness
        new_run(h, max_resumes=0)
        claim_one(h, "W1")
        h.advance_clock(31)
        ensure(h.sweep() == [RUN])
        info = h.run_info(RUN)
        ensure(info["state"] == "FAILED")
        ensure(info["end_code"] == "RESUME_LIMIT")

    def test_swept_run_is_claimed_as_recovering(self) -> None:
        # Sample: Sweep the expired run of W1. W2 claims. Check RECOVERING, generation 2, count 1.
        h = self.harness
        new_run(h)
        claim_one(h, "W1")
        h.advance_clock(31)
        h.sweep()
        second = claim_one(h, "W2")
        ensure(second.state == "RECOVERING")
        ensure(second.generation == 2)
        ensure(h.run_info(RUN)["resume_count"] == 1)

    def test_end_succeeded_refused_with_open_intent(self) -> None:
        # Sample: W1 writes the intent for lot-1. End as SUCCEEDED. Check OPEN_INTENT.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0)
        ensure(code_of(lambda: h.end(RUN, first.generation, "SUCCEEDED", None)) == "OPEN_INTENT")

    def test_a2a_call_class_is_stored(self) -> None:
        # Sample: W1 writes the intent for task-1 as A2A_CALL. The end is refused: OPEN_INTENT.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "task-1", "A2A_CALL", 0)
        ensure(code_of(lambda: h.end(RUN, first.generation, "SUCCEEDED", None)) == "OPEN_INTENT")

    def test_end_failed_keeps_open_reserve_as_held_unknown(self) -> None:
        # Sample: Turn-2 holds 20,000. End as FAILED. Check HELD_UNKNOWN 20,000 and open_intents 1.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "turn-2", "MODEL_CALL", 20_000)
        h.end(RUN, first.generation, "FAILED", "WORKER_ERROR")
        ensure(h.effect_reservation(RUN, "turn-2") == "HELD_UNKNOWN")
        ensure(h.run_info(RUN)["reserved_micro_usd"] == 20_000)
        ensure(last_body(h, "ENDED")["open_intents"] == 1)

    def test_create_run_refuses_other_spec_for_same_request_key(self) -> None:
        # Sample: Create trade-0042 with spec A, then spec B. Check ALREADY_RECORDED.
        h = self.harness
        spec_a = digest_of({"spec": "A"})
        spec_b = digest_of({"spec": "B"})
        h.create_run(RUN, TENANT, REV, spec_digest=spec_a)
        h.create_run(RUN, TENANT, REV, spec_digest=spec_a)
        code = code_of(lambda: h.create_run(RUN, TENANT, REV, spec_digest=spec_b))
        ensure(code == "ALREADY_RECORDED")

    def test_create_run_validates_arguments(self) -> None:
        # Sample: Create a run with spec digest "x": BAD_DIGEST. Create with cap -5: BAD_ARGUMENT.
        h = self.harness
        ensure(code_of(lambda: h.create_run(RUN, TENANT, REV, spec_digest="x")) == "BAD_DIGEST")
        ensure(code_of(lambda: h.create_run(RUN, TENANT, REV, max_micro_usd=-5)) == "BAD_ARGUMENT")


class ClaimContract:
    harness: StoreHarness

    def test_concurrent_claim_gives_one_owner(self) -> None:
        # Sample: Start 8 threads that claim R-TRADE-0042 at once. Check 1 claim, generation 1.
        h = self.harness
        new_run(h)
        results: list[ClaimResult | None] = []
        lock = threading.Lock()

        def worker(index: int) -> None:
            outcome = h.claim(f"W{index}", [REV])
            with lock:
                results.append(outcome)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        won = [r for r in results if r is not None]
        ensure(len(results) == 8)
        ensure(len(won) == 1)
        ensure(won[0].generation == 1)

    def test_double_resume_gives_one_generation(self) -> None:
        # Sample: Expire the lease of W1. W2 and W3 claim. Check 1 RECOVERING claim, generation 2.
        h = self.harness
        new_run(h)
        claim_one(h, "W1")
        h.advance_clock(31)
        second = present(h.claim("W2", [REV]))
        third = h.claim("W3", [REV])
        ensure(second.generation == 2)
        ensure(second.state == "RECOVERING")
        ensure(third is None)

    def test_claim_uses_store_clock_not_worker_clock(self) -> None:
        # Sample: W1 holds a live lease. W2 has a clock 300 s fast. W2 claims. Check no result.
        h = self.harness
        new_run(h)
        claim_one(h, "W1")
        ensure(h.claim("W2", [REV], worker_clock_offset_s=300) is None)

    def test_claim_skips_run_of_other_code_revision(self) -> None:
        # Sample: Create a rev-a1 run. Claim with rev-b2: none. Claim with rev-a1: generation 1.
        h = self.harness
        new_run(h)
        ensure(h.claim("W9", ["rev-b2"]) is None)
        got = present(h.claim("W1", [REV]))
        ensure(got.generation == 1)

    def test_resume_limit_ends_failed(self) -> None:
        # Sample: Set the limit to 3. Expire the lease 4 times. Check FAILED, RESUME_LIMIT, count 3.
        h = self.harness
        new_run(h, max_resumes=3)
        claim_one(h, "W1")
        for index in range(3):
            h.advance_clock(31)
            ensure(h.claim(f"W{index + 2}", [REV]) is not None)
        h.advance_clock(31)
        ensure(h.claim("W9", [REV]) is None)
        info = h.run_info(RUN)
        ensure(info["state"] == "FAILED")
        ensure(info["end_code"] == "RESUME_LIMIT")
        ensure(info["resume_count"] == 3)

    def test_claim_refuses_zero_lease(self) -> None:
        # Sample: Create R-TRADE-0042. W1 claims with lease_seconds 0. Check BAD_ARGUMENT.
        h = self.harness
        new_run(h)
        code = code_of(lambda: h.claim("W1", [REV], lease_seconds=0))
        ensure(code == "BAD_ARGUMENT")

    def test_claim_refuses_empty_code_revisions_and_text(self) -> None:
        # Sample: Claim with revisions [] or the text rev-a1 gives BAD_ARGUMENT. Run stays PENDING.
        h = self.harness
        new_run(h)
        before = (h.run_info(RUN), h.events(RUN))
        ensure(code_of(lambda: h.claim("W1", [])) == "BAD_ARGUMENT")
        ensure(code_of(lambda: h.claim("W1", REV)) == "BAD_ARGUMENT")  # type: ignore[arg-type]
        ensure((h.run_info(RUN), h.events(RUN)) == before)
        ensure(h.run_state(RUN) == "PENDING")
        ensure(present(h.claim("W1", (REV,))).state == "RUNNING")  # type: ignore[arg-type]


class FenceContract:
    harness: StoreHarness

    def _two_generations(self) -> tuple[ClaimResult, ClaimResult]:
        # Sample: W1 claims generation 1. The lease expires. W2 claims generation 2.
        h = self.harness
        new_run(h)
        first = claim_one(h, "W1")
        h.advance_clock(31)
        second = claim_one(h, "W2")
        return first, second

    def test_stale_generation_cannot_append(self) -> None:
        # Sample: W1 has generation 1. W2 claims generation 2. W1 appends a NOTE. Check the fence.
        h = self.harness
        first, _ = self._two_generations()
        code = code_of(lambda: h.append_note(RUN, first.generation, {"app_kind": "stage"}))
        ensure(code == "STALE_GENERATION")

    def test_stale_generation_cannot_write_intent(self) -> None:
        # Sample: W1 has generation 1. W2 claims generation 2. W1 writes intent lot-1. Check fence.
        h = self.harness
        first, _ = self._two_generations()
        before = h.event_kinds(RUN)
        code = code_of(
            lambda: h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0)
        )
        ensure(code == "STALE_GENERATION")
        ensure(h.event_kinds(RUN) == before)

    def test_stale_writer_end_gets_stale_generation(self) -> None:
        # Sample: W2 claims generation 2. W1 ends with generation 1. Check STALE_GENERATION.
        h = self.harness
        first, _ = self._two_generations()
        before = h.event_kinds(RUN)
        code = code_of(lambda: h.end(RUN, first.generation, "FAILED", "WORKER_ERROR"))
        ensure(code == "STALE_GENERATION")
        ensure(h.event_kinds(RUN) == before)
        ensure(h.run_state(RUN) == "RECOVERING")

    def test_stale_writer_end_on_ended_run_gets_stale_generation(self) -> None:
        # Sample: W2 ends the run FAILED. W1 ends with generation 1. Check STALE_GENERATION.
        h = self.harness
        first, second = self._two_generations()
        h.end(RUN, second.generation, "FAILED", "WORKER_ERROR")
        before = h.event_kinds(RUN)
        code = code_of(lambda: h.end(RUN, first.generation, "FAILED", "WORKER_ERROR"))
        ensure(code == "STALE_GENERATION")
        ensure(h.event_kinds(RUN) == before)

    def test_end_of_ended_run_with_current_generation_is_stale(self) -> None:
        # Sample: W2 ends the run FAILED. W2 ends again as LOST. Check STALE_GENERATION.
        h = self.harness
        _, second = self._two_generations()
        h.end(RUN, second.generation, "FAILED", "WORKER_ERROR")
        before = h.event_kinds(RUN)
        code = code_of(lambda: h.end(RUN, second.generation, "LOST", "WORKER_ERROR"))
        ensure(code == "STALE_GENERATION")
        ensure(h.event_kinds(RUN) == before)


class EffectContract:
    harness: StoreHarness

    def test_receipt_requires_matching_intent(self) -> None:
        # Sample: Write a receipt for key lot-9 with no intent. Check RECEIPT_WITHOUT_INTENT.
        h = self.harness
        new_run(h)
        first = claim_one(h, "W1")
        code = code_of(lambda: h.write_receipt(RUN, first.generation, "lot-9", {"shares": 100}))
        ensure(code == "RECEIPT_WITHOUT_INTENT")

    def test_checkpoint_refused_with_open_intent(self) -> None:
        # Sample: Write the intent for lot-1. Ask for a checkpoint. Check OPEN_INTENT.
        h = self.harness
        new_run(h)
        first = claim_one(h, "W1")
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0)
        ensure(code_of(lambda: h.checkpoint(RUN, first.generation)) == "OPEN_INTENT")

    def test_checkpoint_allowed_after_receipt(self) -> None:
        # Sample: Write the intent and the receipt for lot-1. Ask for a checkpoint. Check no error.
        h = self.harness
        new_run(h)
        first = claim_one(h, "W1")
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0)
        h.write_receipt(RUN, first.generation, "lot-1", {"shares": 100})
        h.checkpoint(RUN, first.generation)
        ensure("CHECKPOINT" in h.event_kinds(RUN))

    def test_new_attempt_refused_after_ok_receipt(self) -> None:
        # Sample: W1 writes lot-1 attempt 1 with an OK receipt. Attempt 2 gives ALREADY_RECORDED.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0)
        h.write_receipt(RUN, first.generation, "lot-1", {"shares": 100})
        before = h.event_kinds(RUN)
        code = code_of(
            lambda: h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0, 2)
        )
        ensure(code == "ALREADY_RECORDED")
        ensure(h.event_kinds(RUN) == before)

    def test_new_attempt_refused_after_happened_resolution(self) -> None:
        # Sample: U-OPS resolves lot-1 as HAPPENED with B-77. W2 writes attempt 2. Check refusal.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_UNSAFE", 0)
        h.mark_review(RUN, first.generation, "lot-1", "EFFECT_OUTCOME_UNKNOWN")
        h.resolve_review(RUN, "lot-1", "HAPPENED", "U-OPS", result=BOOKING)
        second = claim_one(h, "W2")
        code = code_of(
            lambda: h.write_intent(RUN, second.generation, "lot-1", "EXTERNAL_UNSAFE", 0, 2)
        )
        ensure(code == "ALREADY_RECORDED")

    def test_new_attempt_refused_while_earlier_attempt_open(self) -> None:
        # Sample: W1 writes lot-2 attempt 1 with no receipt. Attempt 2 gives OPEN_INTENT.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "lot-2", "EXTERNAL_IDEMPOTENT", 0)
        code = code_of(
            lambda: h.write_intent(RUN, first.generation, "lot-2", "EXTERNAL_IDEMPOTENT", 0, 2)
        )
        ensure(code == "OPEN_INTENT")

    def test_attempt_number_gap_refused(self) -> None:
        # Sample: W1 writes lot-2 attempt 1 and an ERROR receipt. Attempt 7 gives BAD_ARGUMENT.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "lot-2", "EXTERNAL_IDEMPOTENT", 0)
        h.write_receipt(RUN, first.generation, "lot-2", {"error": "TIMEOUT"}, outcome="ERROR")
        code = code_of(
            lambda: h.write_intent(RUN, first.generation, "lot-2", "EXTERNAL_IDEMPOTENT", 0, 7)
        )
        ensure(code == "BAD_ARGUMENT")

    def test_attempt_safety_class_change_refused(self) -> None:
        # Sample: Lot-2 attempt 1 is EXTERNAL_IDEMPOTENT with ERROR. Attempt 2 as PURE_READ fails.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "lot-2", "EXTERNAL_IDEMPOTENT", 0)
        h.write_receipt(RUN, first.generation, "lot-2", {"error": "TIMEOUT"}, outcome="ERROR")
        code = code_of(lambda: h.write_intent(RUN, first.generation, "lot-2", "PURE_READ", 0, 2))
        ensure(code == "BAD_ARGUMENT")

    def test_new_attempt_allowed_after_error_receipt(self) -> None:
        # Sample: W1 writes lot-1 attempt 1 and an ERROR receipt with charge 0. Attempt 2 is stored.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0)
        h.write_receipt(RUN, first.generation, "lot-1", {"error": "TIMEOUT"}, outcome="ERROR")
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0, 2)
        intents = [e for e in h.events(RUN) if e["kind"] == "EFFECT_INTENT"]
        ensure([e["attempt"] for e in intents] == [1, 2])

    def test_new_attempt_allowed_after_held_unknown(self) -> None:
        # Sample: Model call turn-2 holds 20,000 as HELD_UNKNOWN. Attempt 2 holds 20,000 more.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "turn-2", "MODEL_CALL", 20_000)
        h.write_resolved(RUN, first.generation, "turn-2", "HELD_UNKNOWN", "U-OPS")
        h.write_intent(RUN, first.generation, "turn-2", "MODEL_CALL", 20_000, 2)
        ensure(h.run_info(RUN)["reserved_micro_usd"] == 40_000)

    def test_different_receipt_for_same_attempt_is_already_recorded(self) -> None:
        # Sample: Booking B-77 has an OK receipt. An ERROR receipt gives ALREADY_RECORDED.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "S-TRADE-CASH", "EXTERNAL_IDEMPOTENT", 0)
        h.write_receipt(RUN, first.generation, "S-TRADE-CASH", {"booking": "B-77", "shares": 100})
        before = h.event_kinds(RUN)
        code = code_of(
            lambda: h.write_receipt(RUN, first.generation, "S-TRADE-CASH", BOOKING, outcome="ERROR")
        )
        ensure(code == "ALREADY_RECORDED")
        ensure(h.event_kinds(RUN) == before)

    def test_identical_receipt_replay_returns_old_event(self) -> None:
        # Sample: Booking B-77 has an OK receipt. The same receipt again adds no event.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "S-TRADE-CASH", "EXTERNAL_IDEMPOTENT", 0)
        result = {"booking": "B-77", "shares": 100}
        h.write_receipt(RUN, first.generation, "S-TRADE-CASH", result)
        before = h.events(RUN)
        h.write_receipt(RUN, first.generation, "S-TRADE-CASH", result)
        after = h.events(RUN)
        ensure(len(after) == len(before))
        ensure(after[-1] == before[-1])
        ensure(h.verify_chain(RUN) is None)

    def test_late_receipt_after_held_unknown_already_recorded(self) -> None:
        # Sample: Turn-2 is HELD_UNKNOWN. A late OK receipt gives ALREADY_RECORDED.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "turn-2", "MODEL_CALL", 20_000)
        h.write_resolved(RUN, first.generation, "turn-2", "HELD_UNKNOWN", "U-OPS")
        before = h.event_kinds(RUN)
        code = code_of(lambda: h.write_receipt(RUN, first.generation, "turn-2", {"text": "late"}))
        ensure(code == "ALREADY_RECORDED")
        ensure(h.run_info(RUN)["reserved_micro_usd"] == 20_000)
        ensure(h.event_kinds(RUN) == before)
        ensure(h.verify_chain(RUN) is None)

    def test_receipt_charge_above_reserve_flagged(self) -> None:
        # Sample: Turn-2 reserves 20,000. An OK receipt charges 30,000. Check over_reserve true.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "turn-2", "MODEL_CALL", 20_000)
        h.write_receipt(RUN, first.generation, "turn-2", {"text": "ok"}, charge_micro_usd=30_000)
        body = last_body(h, "EFFECT_RECEIPT")
        ensure(body["over_reserve"] is True)
        ensure(body["charge_micro_usd"] == 30_000)

    def test_engine_event_unknown_kind_refused(self) -> None:
        # Sample: W1 appends the engine event kind BOGUS to R-TRADE-0042. Check BAD_ARGUMENT.
        h = self.harness
        first = running(h)
        code = code_of(lambda: h.append_engine_event(RUN, first.generation, "BOGUS", {}))
        ensure(code == "BAD_ARGUMENT")

    def test_engine_event_body_size_limit(self) -> None:
        # Sample: W1 appends RESTORED with a body of 5,000 bytes. Check BODY_TOO_LARGE.
        h = self.harness
        first = running(h)
        body = {"pad": "x" * 5000}
        code = code_of(lambda: h.append_engine_event(RUN, first.generation, "RESTORED", body))
        ensure(code == "BODY_TOO_LARGE")

    def test_receipt_refuses_bad_result_digest(self) -> None:
        # Sample: Write the intent for lot-1. A receipt with digest "not-a-digest" gives BAD_DIGEST.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0)
        code = code_of(
            lambda: h.write_receipt(
                RUN, first.generation, "lot-1", {"shares": 100}, result_digest="not-a-digest"
            )
        )
        ensure(code == "BAD_DIGEST")

    def test_effect_key_must_be_digest(self) -> None:
        # Sample: W1 writes an intent with the raw key "lot-1". Check BAD_DIGEST.
        h = self.harness
        first = running(h)
        code = code_of(
            lambda: h.write_intent(
                RUN, first.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0, raw_key=True
            )
        )
        ensure(code == "BAD_DIGEST")

    def test_receipt_body_has_usage_field(self) -> None:
        # Sample: Turn-2 receipt has usage of 1,200 input and 300 output tokens. Check the body.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "turn-2", "MODEL_CALL", 20_000)
        usage = {"input_tokens": 1200, "output_tokens": 300}
        h.write_receipt(RUN, first.generation, "turn-2", {"text": "ok"}, usage=usage)
        ensure(last_body(h, "EFFECT_RECEIPT")["usage"] == usage)


class CancelContract:
    harness: StoreHarness

    def test_cancel_of_pending_run_ends_cancelled(self) -> None:
        # Sample: Create R-TRADE-0042. U-ANA cancels before any claim. Check CANCELLED.
        h = self.harness
        new_run(h)
        h.request_cancel(RUN, "U-ANA")
        ensure(h.run_state(RUN) == "CANCELLED")
        ensure("CANCEL_REQUESTED" in h.event_kinds(RUN))

    def test_cancel_ends_run_in_needs_review(self) -> None:
        # Sample: Lot-1 goes to review. U-OPS cancels for the first time. State is CANCELLED.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_UNSAFE", 0)
        h.mark_review(RUN, first.generation, "lot-1", "EFFECT_OUTCOME_UNKNOWN")
        ensure(h.run_state(RUN) == "NEEDS_REVIEW")
        stored = h.request_cancel(RUN, "U-OPS")
        ensure(stored["kind"] == "CANCEL_REQUESTED")
        ensure(h.run_state(RUN) == "CANCELLED")
        ensure(h.event_kinds(RUN)[-2:] == ["CANCEL_REQUESTED", "ENDED"])

    def test_cancel_of_ended_run_appends_no_event(self) -> None:
        # Sample: U-OPS stops R-TRADE-0042 as CANCELLED. U-ANA cancels. Get ILLEGAL_TRANSITION.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_UNSAFE", 0)
        h.mark_review(RUN, first.generation, "lot-1", "EFFECT_OUTCOME_UNKNOWN")
        h.resolve_review(RUN, "lot-1", "STOP", "U-OPS", stop_state="CANCELLED")
        ensure(h.run_state(RUN) == "CANCELLED")
        count = len(h.event_kinds(RUN))
        ensure(code_of(lambda: h.request_cancel(RUN, "U-ANA")) == "ILLEGAL_TRANSITION")
        ensure(len(h.event_kinds(RUN)) == count)
        ensure("CANCEL_REQUESTED" not in h.event_kinds(RUN))
        ensure(last_body(h, "REVIEW_RESOLVED")["actor"] == "U-OPS")
        other = "R-TRADE-0043"
        h.create_run(other, TENANT, REV)
        second = present(h.claim("W2", [REV]))
        h.end(other, second.generation, "SUCCEEDED", None)
        before = len(h.event_kinds(other))
        ensure(code_of(lambda: h.request_cancel(other, "U-ANA")) == "ILLEGAL_TRANSITION")
        ensure(len(h.event_kinds(other)) == before)


class PayloadContract:
    harness: StoreHarness

    def test_payload_scoped_by_tenant(self) -> None:
        # Sample: Store the DR-7 text for T-ACME. Read the digest as T-OTHER. Check NOT_FOUND.
        h = self.harness
        digest = h.put_payload(TENANT, b"DR-7: Cash trades settle T+1.")
        ensure(h.get_payload(TENANT, digest) == b"DR-7: Cash trades settle T+1.")
        ensure(code_of(lambda: h.get_payload("T-OTHER", digest)) == "NOT_FOUND")

    def _two_runs_with_dr7(self) -> tuple[str, ClaimResult, ClaimResult]:
        # Sample: Store DR-7 for T-ACME. Runs R-TRADE-0042 and R-TRADE-0043 use its digest.
        h = self.harness
        digest = h.put_payload(TENANT, b"DR-7: Cash trades settle T+1.")
        claims: list[ClaimResult] = []
        for run in (RUN, "R-TRADE-0043"):
            h.create_run(run, TENANT, REV)
            got = present(h.claim("W" + str(len(claims) + 1), [REV]))
            h.write_intent(
                got.run_id, got.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0, payload_digest=digest
            )
            h.write_receipt(got.run_id, got.generation, "lot-1", {"shares": 100})
            claims.append(got)
        return digest, claims[0], claims[1]

    def test_purge_keeps_payload_shared_with_live_run(self) -> None:
        # Sample: Runs A and B read DR-7. End A. U-OPS purges A. B still reads DR-7. kept_shared 1.
        h = self.harness
        digest, run_a, run_b = self._two_runs_with_dr7()
        h.end(run_a.run_id, run_a.generation, "SUCCEEDED", None)
        h.purge_payloads(run_a.run_id, "U-OPS")
        ensure(h.get_payload(TENANT, digest) == b"DR-7: Cash trades settle T+1.")
        purged = [e for e in h.events(run_a.run_id) if e["kind"] == "PAYLOAD_PURGED"]
        ensure(purged[-1]["body"].get("kept_shared") == 1)
        ensure(h.run_state(run_b.run_id) == "RUNNING")

    def test_purge_removes_shared_payload_after_last_run_ends(self) -> None:
        # Sample: End A and B. U-OPS purges both. Read DR-7: PAYLOAD_PURGED. One audit row.
        h = self.harness
        digest, run_a, run_b = self._two_runs_with_dr7()
        h.end(run_a.run_id, run_a.generation, "SUCCEEDED", None)
        h.purge_payloads(run_a.run_id, "U-OPS")
        h.end(run_b.run_id, run_b.generation, "SUCCEEDED", None)
        h.purge_payloads(run_b.run_id, "U-OPS")
        ensure(code_of(lambda: h.get_payload(TENANT, digest)) == "PAYLOAD_PURGED")
        ensure(h.purge_audit_count() == 1)

    def test_purge_refuses_empty_reason(self) -> None:
        # Sample: U-OPS purges ended R-TRADE-0042 with reason "". BAD_ARGUMENT, no event.
        h = self.harness
        first = running(h)
        h.end(RUN, first.generation, "SUCCEEDED", None)
        before = h.events(RUN)
        ensure(code_of(lambda: h.purge_payloads(RUN, "U-OPS", reason="")) == "BAD_ARGUMENT")
        ensure(h.events(RUN) == before)

    def test_each_purge_appends_one_purged_event(self) -> None:
        # Sample: U-OPS purges ended R-TRADE-0042 twice with reason retention. Get 2 events.
        h = self.harness
        first = running(h)
        h.end(RUN, first.generation, "SUCCEEDED", None)
        for expected in (1, 2):
            ensure(h.purge_payloads(RUN, "U-OPS", reason="retention") == 0)
            ensure(h.event_kinds(RUN).count("PAYLOAD_PURGED") == expected)
        ensure(last_body(h, "PAYLOAD_PURGED")["actor"] == "U-OPS")


class ReviewContract:
    harness: StoreHarness

    def _in_review(self) -> ClaimResult:
        # Sample: W1 writes the intent for lot-1. Mark review with EFFECT_OUTCOME_UNKNOWN.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_UNSAFE", 0)
        h.mark_review(RUN, first.generation, "lot-1", "EFFECT_OUTCOME_UNKNOWN")
        return first

    def test_happened_resolution_stores_result_digest(self) -> None:
        # Sample: U-OPS resolves lot-1 as HAPPENED with the digest of B-77. State is PENDING.
        h = self.harness
        self._in_review()
        h.resolve_review(RUN, "lot-1", "HAPPENED", "U-OPS", result=BOOKING)
        ensure(last_body(h, "REVIEW_RESOLVED")["result_digest"] == digest_of(BOOKING))
        ensure(h.run_state(RUN) == "PENDING")

    def test_happened_without_result_refused(self) -> None:
        # Sample: U-OPS resolves lot-1 as HAPPENED with no result. Check BAD_ARGUMENT, NEEDS_REVIEW.
        h = self.harness
        self._in_review()
        code = code_of(lambda: h.resolve_review(RUN, "lot-1", "HAPPENED", "U-OPS"))
        ensure(code == "BAD_ARGUMENT")
        ensure(h.run_state(RUN) == "NEEDS_REVIEW")

    def test_resolve_review_refuses_empty_actor(self) -> None:
        # Sample: R-TRADE-0042 waits for review of lot-1. Resolve with actor "". Check BAD_ARGUMENT.
        h = self.harness
        self._in_review()
        code = code_of(lambda: h.resolve_review(RUN, "lot-1", "CONTINUE", ""))
        ensure(code == "BAD_ARGUMENT")

    def test_resolve_review_refuses_key_not_under_review(self) -> None:
        # Sample: R-TRADE-0042 waits for review of lot-1. U-OPS resolves lot-9. Check BAD_ARGUMENT.
        h = self.harness
        self._in_review()
        code = code_of(lambda: h.resolve_review(RUN, "lot-9", "CONTINUE", "U-OPS"))
        ensure(code == "BAD_ARGUMENT")

    def test_resolve_review_to_pending_wait_code(self) -> None:
        # Sample: Resolve lot-1 as CONTINUE. State is PENDING and wait_code is None.
        h = self.harness
        self._in_review()
        h.resolve_review(RUN, "lot-1", "CONTINUE", "U-OPS")
        ensure(h.run_state(RUN) == "PENDING")
        ensure(h.run_info(RUN)["wait_code"] is None)

    def test_resolve_review_stop_ends_failed_without_wait_code(self) -> None:
        # Sample: Resolve lot-1 as STOP. State is FAILED and wait_code is None.
        h = self.harness
        self._in_review()
        h.resolve_review(RUN, "lot-1", "STOP", "U-OPS")
        ensure(h.run_state(RUN) == "FAILED")
        ensure(h.run_info(RUN)["wait_code"] is None)

    def test_resolve_review_stop_state_must_be_failed_or_cancelled(self) -> None:
        # Sample: Resolve lot-1 with stop_state RUNNING for CONTINUE, STOP and HAPPENED. Refused.
        h = self.harness
        self._in_review()
        before = (h.run_info(RUN), h.events(RUN))
        for decision in ("CONTINUE", "STOP", "HAPPENED"):
            code = code_of(
                lambda d=decision: h.resolve_review(
                    RUN, "lot-1", d, "U-OPS", result=BOOKING, stop_state="RUNNING"
                )
            )
            ensure(code == "BAD_ARGUMENT")
            ensure((h.run_info(RUN), h.events(RUN)) == before)
        ensure(h.run_state(RUN) == "NEEDS_REVIEW")
        h.resolve_review(RUN, "lot-1", "CONTINUE", "U-OPS", stop_state="CANCELLED")
        ensure(h.run_state(RUN) == "PENDING")


class TenantContract:
    harness: StoreHarness

    def test_run_methods_refuse_other_tenant(self) -> None:
        # Sample: W1 claims R-TRADE-0042 of T-ACME. Six calls as T-OTHER give RUN_NOT_FOUND.
        h = self.harness
        running(h)
        names = ["get_run", "read_events", "verify_chain", "latest_checkpoint"]
        names += ["heartbeat", "append_note"]
        for name in names:
            ensure(code_of(lambda n=name: h.call_as_tenant("T-OTHER", n, RUN)) == "RUN_NOT_FOUND")

    def test_wrong_tenant_cannot_cancel_run(self) -> None:
        # Sample: T-OTHER cancels R-TRADE-0042 of T-ACME. Check RUN_NOT_FOUND, PENDING, no event.
        h = self.harness
        new_run(h)
        code = code_of(lambda: h.request_cancel(RUN, "U-ANA", tenant="T-OTHER"))
        ensure(code == "RUN_NOT_FOUND")
        ensure(h.run_state(RUN) == "PENDING")
        ensure("CANCEL_REQUESTED" not in h.event_kinds(RUN))


class LogContract:
    harness: StoreHarness

    def test_hash_chain_detects_changed_event(self) -> None:
        # Sample: Record 6 events for R-TRADE-0042. Change event 3 as admin. Check broken at 3.
        h = self.harness
        new_run(h)
        first = claim_one(h, "W1")
        for stage in ("DESIGN", "PLAN", "BUILD"):
            h.append_note(RUN, first.generation, {"stage": stage})
        ensure(h.verify_chain(RUN) is None)
        h.tamper_event(RUN, 3)
        ensure(h.verify_chain(RUN) == 3)

    def _six_events(self) -> None:
        # Sample: Record 6 events for R-TRADE-0042 with 5 NOTE events after the claim.
        h = self.harness
        first = running(h)
        for stage in ("DESIGN", "PLAN", "BUILD", "TEST"):
            h.append_note(RUN, first.generation, {"stage": stage})
        ensure(len(h.event_kinds(RUN)) == 6)

    def test_hash_chain_detects_changed_version(self) -> None:
        # Sample: Record 6 events. Set v of event 3 to 2. Check CHAIN_BROKEN at seq 3.
        h = self.harness
        self._six_events()
        h.tamper_version(RUN, 3)
        ensure(h.verify_chain(RUN) == 3)

    def test_hash_chain_detects_deleted_last_event(self) -> None:
        # Sample: Record 6 events. Remove event 6. Check CHAIN_BROKEN.
        h = self.harness
        self._six_events()
        h.drop_last_event(RUN)
        ensure(h.verify_chain(RUN) is not None)


class RepeatContract:
    harness: StoreHarness

    def _intent_repeat_base(self) -> tuple[ClaimResult, dict[str, Any]]:
        # Sample: W1 writes the intent of model call turn-2 with reserve 20,000.
        h = self.harness
        first = running(h)
        stored = h.write_intent(RUN, first.generation, "turn-2", "MODEL_CALL", 20_000)
        return first, stored

    def test_intent_repeat_with_other_reserve_already_recorded(self) -> None:
        # Sample: Turn-2 holds 20,000. A repeat with 30,000 gives ALREADY_RECORDED. The hold stays.
        h = self.harness
        first, stored = self._intent_repeat_base()
        before = h.events(RUN)
        again = h.write_intent(RUN, first.generation, "turn-2", "MODEL_CALL", 20_000)
        ensure(again == stored)
        code = code_of(
            lambda: h.write_intent(RUN, first.generation, "turn-2", "MODEL_CALL", 30_000)
        )
        ensure(code == "ALREADY_RECORDED")
        ensure(h.events(RUN) == before)
        ensure(h.read_effects(RUN)[0]["reserved_micro_usd"] == 20_000)
        ensure(h.run_info(RUN)["reserved_micro_usd"] == 20_000)

    def test_intent_repeat_with_other_payload_digest_already_recorded(self) -> None:
        # Sample: Lot-1 names the DR-7 text. A repeat with the DR-8 text gives ALREADY_RECORDED.
        h = self.harness
        first = running(h)
        dr7 = h.put_payload(TENANT, b"DR-7: Cash trades settle T+1.")
        dr8 = h.put_payload(TENANT, b"DR-8: Lots have 100 shares.")
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0, payload_digest=dr7)
        before = h.events(RUN)
        for other in (dr8, None):
            code = code_of(
                lambda o=other: h.write_intent(
                    RUN, first.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0, payload_digest=o
                )
            )
            ensure(code == "ALREADY_RECORDED")
        ensure(h.events(RUN) == before)

    def test_create_run_repeat_with_other_fields_already_recorded(self) -> None:
        # Sample: Run R-TRADE-0042 exists. Repeat with another pin, revision, cap or actor. Refused.
        h = self.harness
        h.create_run(RUN, TENANT, REV)
        h.create_run(RUN, TENANT, REV)
        changes: list[dict[str, Any]] = [
            {"pins": {"model": "scripted-2"}},
            {"max_micro_usd": 200_000},
            {"requester": "U-BEN"},
            {"principal": "A-TRADER"},
            {"recovery": False},
            {"max_resumes": 5},
        ]
        for change in changes:
            code = code_of(lambda c=change: h.create_run(RUN, TENANT, REV, **c))
            ensure(code == "ALREADY_RECORDED")
        ensure(code_of(lambda: h.create_run(RUN, TENANT, "rev-b2")) == "ALREADY_RECORDED")
        ensure(h.event_kinds(RUN) == ["RUN_CREATED"])

    def test_receipt_repeat_with_one_changed_field_already_recorded(self) -> None:
        # Sample: Booking B-77 has an OK receipt with charge 0. Change one field. Get a refusal.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "S-TRADE-CASH", "EXTERNAL_IDEMPOTENT", 0)
        result = {"booking": "B-77", "shares": 100}
        h.write_receipt(RUN, first.generation, "S-TRADE-CASH", result)
        before = h.events(RUN)
        changes: list[dict[str, Any]] = [
            {"charge_micro_usd": 5},
            {"outcome": "ERROR"},
            {"usage": {"input_tokens": 1}},
            {"result_digest": digest_of({"booking": "B-78"})},
        ]
        for change in changes:
            code = code_of(
                lambda c=change: h.write_receipt(RUN, first.generation, "S-TRADE-CASH", result, **c)
            )
            ensure(code == "ALREADY_RECORDED")
        ensure(h.events(RUN) == before)

    def test_receipt_repeat_usage_none_equals_empty(self) -> None:
        # Sample: Turn-2 receipt has no usage. A repeat with usage {} returns the same event.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "turn-2", "MODEL_CALL", 20_000)
        stored = h.write_receipt(RUN, first.generation, "turn-2", {"text": "ok"})
        again = h.write_receipt(RUN, first.generation, "turn-2", {"text": "ok"}, usage={})
        ensure(again == stored)
        ensure(len([e for e in h.events(RUN) if e["kind"] == "EFFECT_RECEIPT"]) == 1)

    def test_resolved_repeat_returns_event_and_other_actor_refused(self) -> None:
        # Sample: U-OPS resolves turn-2 as HELD_UNKNOWN. U-OPS again: same event. U-BEN: refused.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "turn-2", "MODEL_CALL", 20_000)
        stored = h.write_resolved(RUN, first.generation, "turn-2", "HELD_UNKNOWN", "U-OPS")
        before = h.events(RUN)
        ensure(h.write_resolved(RUN, first.generation, "turn-2", "HELD_UNKNOWN", "U-OPS") == stored)
        code = code_of(
            lambda: h.write_resolved(RUN, first.generation, "turn-2", "HELD_UNKNOWN", "U-BEN")
        )
        ensure(code == "ALREADY_RECORDED")
        ensure(h.events(RUN) == before)

    def _review_of_lot_1(self) -> None:
        # Sample: W1 writes the intent of lot-1. Mark review with EFFECT_OUTCOME_UNKNOWN.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_UNSAFE", 0)
        h.mark_review(RUN, first.generation, "lot-1", "EFFECT_OUTCOME_UNKNOWN")

    def test_resolve_review_identical_repeat_returns_event(self) -> None:
        # Sample: U-OPS resolves lot-1 as CONTINUE. U-OPS again: same event, same count of events.
        h = self.harness
        self._review_of_lot_1()
        stored = h.resolve_review(RUN, "lot-1", "CONTINUE", "U-OPS")
        count = len(h.events(RUN))
        ensure(h.resolve_review(RUN, "lot-1", "CONTINUE", "U-OPS") == stored)
        ensure(len(h.events(RUN)) == count)
        ensure(h.run_state(RUN) == "PENDING")

    def test_resolve_review_repeat_with_other_actor_already_recorded(self) -> None:
        # Sample: U-OPS resolves lot-1 as CONTINUE. U-BEN repeats as CONTINUE. Get a refusal.
        h = self.harness
        self._review_of_lot_1()
        h.resolve_review(RUN, "lot-1", "CONTINUE", "U-OPS")
        count = len(h.events(RUN))
        code = code_of(lambda: h.resolve_review(RUN, "lot-1", "CONTINUE", "U-BEN"))
        ensure(code == "ALREADY_RECORDED")
        ensure(len(h.events(RUN)) == count)

    def test_cancel_repeat_same_actor_returns_event(self) -> None:
        # Sample: U-ANA cancels a RUNNING run. U-ANA again: same event. U-BEN: ALREADY_RECORDED.
        h = self.harness
        running(h)
        stored = h.request_cancel(RUN, "U-ANA")
        ensure(stored["kind"] == "CANCEL_REQUESTED")
        count = len(h.events(RUN))
        ensure(h.request_cancel(RUN, "U-ANA") == stored)
        ensure(code_of(lambda: h.request_cancel(RUN, "U-BEN")) == "ALREADY_RECORDED")
        ensure(len(h.events(RUN)) == count)

    def test_cancel_repeat_on_cancelled_run_returns_first_event(self) -> None:
        # Sample: U-ANA cancels a PENDING run. U-ANA again gives the first event. U-BEN is refused.
        h = self.harness
        new_run(h)
        stored = h.request_cancel(RUN, "U-ANA")
        ensure(stored["kind"] == "CANCEL_REQUESTED")
        count = len(h.events(RUN))
        again = h.request_cancel(RUN, "U-ANA")
        ensure(again == stored)
        ensure(again["seq"] == stored["seq"])
        ensure(code_of(lambda: h.request_cancel(RUN, "U-BEN")) == "ALREADY_RECORDED")
        ensure(len(h.events(RUN)) == count)

    CANCEL_STATES = (
        "PENDING",
        "RUNNING",
        "RECOVERING",
        "NEEDS_REVIEW",
        "NEEDS_REVIEW_AFTER_CANCEL",
        "ENDED_CANCELLED",
    )

    def _run_for_cancel(self, state: str) -> None:
        # Sample: Make R-TRADE-0042 for T-ACME wait in the named state. Lot-1 is the review key.
        h = self.harness
        new_run(h)
        if state == "PENDING":
            return
        first = claim_one(h, "W1")
        if state == "RUNNING":
            return
        if state == "RECOVERING":
            h.advance_clock(31)
            h.sweep()
            claim_one(h, "W2")
            return
        if state == "NEEDS_REVIEW_AFTER_CANCEL":
            h.request_cancel(RUN, "U-OPS")
        if state in ("NEEDS_REVIEW", "NEEDS_REVIEW_AFTER_CANCEL"):
            h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_UNSAFE", 0)
            h.mark_review(RUN, first.generation, "lot-1", "EFFECT_OUTCOME_UNKNOWN")
            return
        h.request_cancel(RUN, "U-OPS")
        h.end(RUN, first.generation, "CANCELLED", None)

    def test_cancel_identical_repeat_returns_first_event_in_each_state(self) -> None:
        # Sample: U-OPS cancels in 6 states. U-OPS again gives the same seq and adds no event.
        h = self.harness
        for state in self.CANCEL_STATES:
            h.reset()
            self._run_for_cancel(state)
            if state != "ENDED_CANCELLED" and state != "NEEDS_REVIEW_AFTER_CANCEL":
                stored = h.request_cancel(RUN, "U-OPS")
            else:
                stored = next(e for e in h.events(RUN) if e["kind"] == "CANCEL_REQUESTED")
            ensure(stored["kind"] == "CANCEL_REQUESTED")
            count = len(h.events(RUN))
            again = h.request_cancel(RUN, "U-OPS")
            ensure(again == stored)
            ensure(again["seq"] == stored["seq"])
            ensure(len(h.events(RUN)) == count)

    def test_cancel_by_other_actor_already_recorded_in_each_state(self) -> None:
        # Sample: U-OPS cancels in 6 states. U-ANA cancels next. ALREADY_RECORDED, no new event.
        h = self.harness
        for state in self.CANCEL_STATES:
            h.reset()
            self._run_for_cancel(state)
            if state not in ("ENDED_CANCELLED", "NEEDS_REVIEW_AFTER_CANCEL"):
                h.request_cancel(RUN, "U-OPS")
            count = len(h.events(RUN))
            ensure(code_of(lambda: h.request_cancel(RUN, "U-ANA")) == "ALREADY_RECORDED")
            ensure(len(h.events(RUN)) == count)

    def test_cancel_after_needs_review_cancel_keeps_run_in_review(self) -> None:
        # Sample: U-OPS cancels a RUNNING run. Lot-1 goes to review. U-OPS again: NEEDS_REVIEW.
        h = self.harness
        self._run_for_cancel("NEEDS_REVIEW_AFTER_CANCEL")
        ensure(h.run_state(RUN) == "NEEDS_REVIEW")
        again = h.request_cancel(RUN, "U-OPS")
        ensure(again["kind"] == "CANCEL_REQUESTED")
        ensure(h.run_state(RUN) == "NEEDS_REVIEW")

    def _two_reviews_of_lot_1(self) -> tuple[int, int]:
        # Sample: Review 1 of lot-1 ends NOT_HAPPENED. W2 retries lot-1. Review 2 opens. Get 2 seqs.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_UNSAFE", 0)
        h.mark_review(RUN, first.generation, "lot-1", "EFFECT_OUTCOME_UNKNOWN")
        seq_1 = self._review_seqs()[0]
        h.resolve_review(RUN, "lot-1", "NOT_HAPPENED", "U-OPS", review_seq=seq_1)
        second = claim_one(h, "W2")
        h.write_intent(RUN, second.generation, "lot-1", "EXTERNAL_UNSAFE", 0, attempt=2)
        h.mark_review(RUN, second.generation, "lot-1", "EFFECT_OUTCOME_UNKNOWN")
        seqs = self._review_seqs()
        return seqs[0], seqs[1]

    def _review_seqs(self) -> list[int]:
        # Sample: Read the events of R-TRADE-0042. Get the seq of each NEEDS_REVIEW event.
        return [e["seq"] for e in self.harness.events(RUN) if e["kind"] == "NEEDS_REVIEW"]

    def test_review_seq_repeat_of_old_review_returns_its_event(self) -> None:
        # Sample: Review 1 ends NOT_HAPPENED. Review 2 opens. Repeat of review 1 call: same event.
        h = self.harness
        seq_1, _ = self._two_reviews_of_lot_1()
        resolved = [e for e in h.events(RUN) if e["kind"] == "REVIEW_RESOLVED"]
        ensure(len(resolved) == 1)
        count = len(h.events(RUN))
        again = h.resolve_review(RUN, "lot-1", "NOT_HAPPENED", "U-OPS", review_seq=seq_1)
        ensure(again == resolved[0])
        ensure(len(h.events(RUN)) == count)
        ensure(h.run_state(RUN) == "NEEDS_REVIEW")

    def test_review_seq_unknown_not_found_and_different_call_already_recorded(self) -> None:
        # Sample: Seq 1 names no NEEDS_REVIEW: NOT_FOUND. Review 1 resolved again as STOP: refused.
        h = self.harness
        seq_1, seq_2 = self._two_reviews_of_lot_1()
        before = (h.run_info(RUN), h.events(RUN))
        for seq in (1, seq_2 + 50):
            code = code_of(
                lambda s=seq: h.resolve_review(RUN, "lot-1", "CONTINUE", "U-OPS", review_seq=s)
            )
            ensure(code == "NOT_FOUND")
        code = code_of(lambda: h.resolve_review(RUN, "lot-1", "STOP", "U-OPS", review_seq=seq_1))
        ensure(code == "ALREADY_RECORDED")
        ensure((h.run_info(RUN), h.events(RUN)) == before)

    def test_end_exact_repeat_returns_ended_event(self) -> None:
        # Sample: W1 ends FAILED with WORKER_ERROR. The same end again returns the ENDED event.
        h = self.harness
        first = running(h)
        stored = h.end(RUN, first.generation, "FAILED", "WORKER_ERROR")
        ensure(stored["kind"] == "ENDED")
        count = len(h.events(RUN))
        ensure(h.end(RUN, first.generation, "FAILED", "WORKER_ERROR") == stored)
        ensure(
            code_of(lambda: h.end(RUN, first.generation, "FAILED", "RESUME_LIMIT"))
            == "STALE_GENERATION"
        )
        ensure(
            code_of(lambda: h.end(RUN, first.generation, "LOST", "WORKER_ERROR"))
            == "STALE_GENERATION"
        )
        ensure(len(h.events(RUN)) == count)


class PayloadRuleContract:
    harness: StoreHarness

    def test_write_names_missing_payload_not_found(self) -> None:
        # Sample: Each of 5 writes names the DR-9 digest that nobody put. Each gives NOT_FOUND.
        h = self.harness
        first = running(h)
        gen = first.generation
        absent = digest_of({"payload": "DR-9"})
        before = h.events(RUN)
        code = code_of(
            lambda: h.write_intent(
                RUN, gen, "lot-1", "EXTERNAL_IDEMPOTENT", 0, payload_digest=absent
            )
        )
        ensure(code == "NOT_FOUND")
        ensure(h.events(RUN) == before)
        h.write_intent(RUN, gen, "lot-1", "EXTERNAL_IDEMPOTENT", 0)
        code = code_of(
            lambda: h.write_receipt(RUN, gen, "lot-1", BOOKING, result_payload_digest=absent)
        )
        ensure(code == "NOT_FOUND")
        h.write_receipt(RUN, gen, "lot-1", BOOKING)
        h.write_intent(RUN, gen, "turn-2", "MODEL_CALL", 20_000)
        code = code_of(
            lambda: h.write_resolved(
                RUN, gen, "turn-2", "HELD_UNKNOWN", "U-OPS", result_payload_digest=absent
            )
        )
        ensure(code == "NOT_FOUND")
        h.write_resolved(RUN, gen, "turn-2", "HELD_UNKNOWN", "U-OPS")
        code = code_of(lambda: h.checkpoint(RUN, gen, state_bytes=b"{}", put=False))
        ensure(code == "NOT_FOUND")
        h.write_intent(RUN, gen, "lot-3", "EXTERNAL_UNSAFE", 0)
        h.mark_review(RUN, gen, "lot-3", "EFFECT_OUTCOME_UNKNOWN")
        code = code_of(
            lambda: h.resolve_review(
                RUN, "lot-3", "CONTINUE", "U-OPS", result_payload_digest=absent
            )
        )
        ensure(code == "NOT_FOUND")
        ensure(h.run_state(RUN) == "NEEDS_REVIEW")
        ensure(h.verify_chain(RUN) is None)

    def test_write_names_purged_payload_refused(self) -> None:
        # Sample: U-OPS purges the DR-7 text of ended run A. Run B names its digest. Get PURGED.
        h = self.harness
        digest = h.put_payload(TENANT, b"DR-7: Cash trades settle T+1.")
        new_run(h)
        run_a = claim_one(h, "W1")
        h.write_intent(
            RUN, run_a.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0, payload_digest=digest
        )
        h.write_receipt(RUN, run_a.generation, "lot-1", BOOKING)
        h.end(RUN, run_a.generation, "SUCCEEDED", None)
        h.purge_payloads(RUN, "U-OPS")
        h.create_run("R-TRADE-0043", TENANT, REV)
        run_b = claim_one(h, "W2")
        code = code_of(
            lambda: h.write_intent(
                run_b.run_id,
                run_b.generation,
                "lot-1",
                "EXTERNAL_IDEMPOTENT",
                0,
                payload_digest=digest,
            )
        )
        ensure(code == "PAYLOAD_PURGED")
        h.put_payload(TENANT, b"DR-7: Cash trades settle T+1.")
        h.write_intent(
            run_b.run_id, run_b.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0, payload_digest=digest
        )

    def test_checkpoint_after_purge_of_shared_payload(self) -> None:
        # Sample: Runs A and B put {}. A ends and U-OPS purges. B checkpoint is OK or PURGED.
        h = self.harness
        h.create_run(RUN, TENANT, REV)
        h.create_run("R-TRADE-0043", TENANT, REV)
        run_a = claim_one(h, "W1")
        run_b = claim_one(h, "W2")
        h.checkpoint(run_a.run_id, run_a.generation, state_bytes=b"{}")
        h.put_payload(TENANT, b"{}")
        h.end(run_a.run_id, run_a.generation, "SUCCEEDED", None)
        h.purge_payloads(run_a.run_id, "U-OPS")
        code = code_of(
            lambda: h.checkpoint(run_b.run_id, run_b.generation, state_bytes=b"{}", put=False)
        )
        ensure(code in {"NO_ERROR", "PAYLOAD_PURGED"})
        if code == "PAYLOAD_PURGED":
            h.put_payload(TENANT, b"{}")
            h.checkpoint(run_b.run_id, run_b.generation, state_bytes=b"{}", put=False)
        ensure(h.get_payload(TENANT, sha256_hex(b"{}")) == b"{}")
        ensure("CHECKPOINT" in h.event_kinds(run_b.run_id))
        ensure(h.verify_chain(run_b.run_id) is None)


class CodeRuleContract:
    harness: StoreHarness

    def test_end_failed_without_code_refused(self) -> None:
        # Sample: W1 ends R-TRADE-0042 as FAILED with no code. Get BAD_ARGUMENT. State RUNNING.
        h = self.harness
        first = running(h)
        before = h.events(RUN)
        ensure(code_of(lambda: h.end(RUN, first.generation, "FAILED", None)) == "BAD_ARGUMENT")
        ensure(code_of(lambda: h.end(RUN, first.generation, "LOST", None)) == "BAD_ARGUMENT")
        code = code_of(lambda: h.end(RUN, first.generation, "SUCCEEDED", "WORKER_ERROR"))
        ensure(code == "BAD_ARGUMENT")
        ensure(code_of(lambda: h.end(RUN, first.generation, "FAILED", "BANANA")) == "BAD_ARGUMENT")
        ensure(h.run_state(RUN) == "RUNNING")
        ensure(h.events(RUN) == before)

    def test_mark_review_without_effect_not_found(self) -> None:
        # Sample: W1 marks review for lot-1 before any intent. Get NOT_FOUND. State RUNNING.
        h = self.harness
        first = running(h)
        before = h.events(RUN)
        code = code_of(
            lambda: h.mark_review(RUN, first.generation, "lot-1", "EFFECT_OUTCOME_UNKNOWN")
        )
        ensure(code == "NOT_FOUND")
        ensure(h.run_state(RUN) == "RUNNING")
        ensure(h.events(RUN) == before)


class ArgumentContract:
    harness: StoreHarness

    def _snapshot(self) -> tuple[Any, ...]:
        # Sample: Read run info, 7 events and 3 effects of R-TRADE-0042 before a refused write.
        h = self.harness
        return (h.run_info(RUN), h.events(RUN), h.read_effects(RUN))

    def test_refused_write_changes_nothing(self) -> None:
        # Sample: Lot-3 is open. Send 14 bad writes. Run, events and effects stay equal.
        h = self.harness
        first = running(h)
        gen = first.generation
        h.write_intent(RUN, gen, "lot-1", "EXTERNAL_IDEMPOTENT", 0)
        h.write_receipt(RUN, gen, "lot-1", BOOKING)
        h.write_intent(RUN, gen, "turn-2", "MODEL_CALL", 20_000)
        h.write_intent(RUN, gen, "lot-3", "EXTERNAL_IDEMPOTENT", 0)
        price: Any = 1.5
        spec_b = digest_of({"spec": "B"})
        cases: list[tuple[str, Any]] = [
            ("ALREADY_RECORDED", lambda: h.create_run(RUN, TENANT, REV, spec_digest=spec_b)),
            ("FLOAT_IN_HASHED_BODY", lambda: h.append_note(RUN, gen, {"price": price})),
            ("BAD_ARGUMENT", lambda: h.append_engine_event(RUN, gen, "BOGUS", {})),
            (
                "BAD_ARGUMENT",
                lambda: h.write_intent(RUN, gen, "lot-4", "EXTERNAL_IDEMPOTENT", price),
            ),
            (
                "BAD_ARGUMENT",
                lambda: h.write_receipt(RUN, gen, "turn-2", BOOKING, charge_micro_usd=price),
            ),
            (
                "BAD_ARGUMENT",
                lambda: h.write_resolved(RUN, gen, "lot-3", "HAPPENED", "U-OPS"),
            ),
            ("OPEN_INTENT", lambda: h.checkpoint(RUN, gen)),
            ("OPEN_INTENT", lambda: h.end(RUN, gen, "SUCCEEDED", None)),
            ("BAD_ARGUMENT", lambda: h.end(RUN, gen, "FAILED", None)),
            (
                "NOT_FOUND",
                lambda: h.mark_review(RUN, gen, "lot-9", "EFFECT_OUTCOME_UNKNOWN"),
            ),
            ("ILLEGAL_TRANSITION", lambda: h.resolve_review(RUN, "lot-3", "CONTINUE", "U-OPS")),
            ("BAD_ARGUMENT", lambda: h.request_cancel(RUN, "")),
            ("BAD_ARGUMENT", lambda: h.heartbeat(RUN, gen, lease_seconds=0)),
            ("RUN_NOT_ENDED", lambda: h.purge_payloads(RUN, "U-OPS")),
        ]
        before = self._snapshot()
        for expected, action in cases:
            ensure(code_of(action) == expected)
            ensure(self._snapshot() == before)
        ensure(h.verify_chain(RUN) is None)

    def test_refused_claim_and_resolve_change_nothing(self) -> None:
        # Sample: Claim as W plus a lone surrogate or lease 0, 86401, 2**70, True. No change.
        h = self.harness
        new_run(h)
        bad_leases: list[Any] = [0, 86_401, 2**70, True]
        for expired in (False, True):
            if expired:
                gen = claim_one(h, "W1").generation
                h.advance_clock(31)
            before = self._snapshot()
            ensure(code_of(lambda: h.claim("W" + LONE, [REV])) == "BAD_ARGUMENT")
            for lease in bad_leases:
                ensure(
                    code_of(lambda v=lease: h.claim("W2", [REV], lease_seconds=v)) == "BAD_ARGUMENT"
                )
            ensure(self._snapshot() == before)
        ensure(h.run_state(RUN) == "RUNNING")
        h.advance_clock(-31)
        h.write_intent(RUN, gen, "turn-2", "MODEL_CALL", 20_000)
        before = self._snapshot()
        code = code_of(lambda: h.write_resolved(RUN, gen, "turn-2", "HELD_UNKNOWN", "O" + LONE))
        ensure(code == "BAD_ARGUMENT")
        ensure(self._snapshot() == before)
        ensure(
            h.write_resolved(RUN, gen, "turn-2", "HELD_UNKNOWN", "U-OPS")["kind"]
            == "EFFECT_RESOLVED"
        )

    def test_refused_resolve_review_actor_changes_nothing(self) -> None:
        # Sample: Lot-1 waits for review. U-OPS name "O" plus a lone surrogate gives BAD_ARGUMENT.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_UNSAFE", 0)
        h.mark_review(RUN, first.generation, "lot-1", "EFFECT_OUTCOME_UNKNOWN")
        before = self._snapshot()
        for decision in ("CONTINUE", "STOP", "NOT_HAPPENED"):
            code = code_of(lambda d=decision: h.resolve_review(RUN, "lot-1", d, "O" + LONE))
            ensure(code == "BAD_ARGUMENT")
            ensure(self._snapshot() == before)
        ensure(h.run_state(RUN) == "NEEDS_REVIEW")
        h.resolve_review(RUN, "lot-1", "CONTINUE", "U-OPS")
        ensure(h.run_state(RUN) == "PENDING")

    def test_bad_claim_does_not_block_sweep_or_later_claim(self) -> None:
        # Sample: T-ACME and T-BETA each own a run. Bad claim W1 plus surrogate. Sweep, claim work.
        h = self.harness
        h.create_run(RUN, TENANT, REV)
        h.create_run("R-TRADE-0099", "T-BETA", REV)
        ensure(code_of(lambda: h.claim("W" + LONE, [REV])) == "BAD_ARGUMENT")
        first = claim_one(h, "W1")
        second = claim_one(h, "W2")
        ensure({first.run_id, second.run_id} == {RUN, "R-TRADE-0099"})
        h.advance_clock(31)
        ensure(code_of(lambda: h.claim("W" + LONE, [REV])) == "BAD_ARGUMENT")
        ensure(sorted(h.sweep()) == sorted([RUN, "R-TRADE-0099"]))
        for run in (RUN, "R-TRADE-0099"):
            ensure(h.run_state(run) == "PENDING")
        h.create_run("R-TRADE-0100", TENANT, REV)
        ensure(h.claim("W3", [REV]) is not None)

    def test_lease_seconds_bounds_for_claim_and_heartbeat(self) -> None:
        # Sample: Heartbeat with lease 0 or 86401 gives BAD_ARGUMENT. Lease 1 and 86400 pass.
        h = self.harness
        h.create_run(RUN, TENANT, REV)
        h.create_run("R-TRADE-0043", TENANT, REV)
        low = present(h.claim("W1", [REV], lease_seconds=1))
        high = present(h.claim("W2", [REV], lease_seconds=86_400))
        before = self._snapshot()
        for lease in (0, 86_401, True):
            ensure(
                code_of(lambda v=lease: h.heartbeat(low.run_id, low.generation, v))
                == "BAD_ARGUMENT"
            )
        ensure(self._snapshot() == before)
        h.heartbeat(low.run_id, low.generation, 86_400)
        h.heartbeat(high.run_id, high.generation, 1)
        ensure(h.run_state(low.run_id) == "RUNNING" and h.run_state(high.run_id) == "RUNNING")

    def test_enum_argument_accepts_text_value(self) -> None:
        # Sample: Intent with safety class "MODEL_CALL" passes. Class "BANANA" gives BAD_ARGUMENT.
        h = self.harness
        first = running(h)
        gen = first.generation
        h.write_intent(RUN, gen, "turn-2", "MODEL_CALL", 20_000)
        before = self._snapshot()
        ensure(code_of(lambda: h.write_intent(RUN, gen, "lot-1", "BANANA", 0)) == "BAD_ARGUMENT")
        ensure(
            code_of(lambda: h.write_receipt(RUN, gen, "turn-2", {}, outcome="BANANA"))
            == "BAD_ARGUMENT"
        )
        ensure(
            code_of(lambda: h.write_resolved(RUN, gen, "turn-2", "BANANA", "U-OPS"))
            == "BAD_ARGUMENT"
        )
        ensure(code_of(lambda: h.end(RUN, gen, "BANANA", None)) == "BAD_ARGUMENT")
        ensure(code_of(lambda: h.mark_review(RUN, gen, "turn-2", "BANANA")) == "BAD_ARGUMENT")
        ensure(self._snapshot() == before)
        ensure(h.read_effects(RUN)[0]["state"] == "INTENT")

    def test_run_created_body_keys(self) -> None:
        # Sample: Create R-TRADE-0042 for T-ACME. The RUN_CREATED body has exactly 10 keys.
        h = self.harness
        new_run(h)
        body = h.events(RUN)[0]["body"]
        ensure(
            set(body)
            == {
                "tenant",
                "request_key",
                "spec_digest",
                "pins",
                "code_revision",
                "max_micro_usd",
                "max_resumes",
                "recovery_policy",
                "requester",
                "principal",
            }
        )
        ensure(body["tenant"] == TENANT and body["recovery_policy"] == "ON")

    def test_wrong_tenant_same_as_missing_run(self) -> None:
        # Sample: T-OTHER calls 17 methods for R-TRADE-0042 and for R-TRADE-9999. Same refusal.
        h = self.harness
        running(h)
        before = self._snapshot()
        names = [
            "get_run",
            "read_events",
            "read_effects",
            "verify_chain",
            "latest_checkpoint",
            "heartbeat",
            "append_note",
            "append_engine_event",
            "write_intent",
            "write_receipt",
            "write_resolved",
            "checkpoint",
            "end",
            "request_cancel",
            "mark_review",
            "resolve_review",
            "purge_payloads",
        ]
        for name in names:
            known = refusal(lambda n=name: h.call_as_tenant("T-OTHER", n, RUN))
            missing = refusal(lambda n=name: h.call_as_tenant("T-OTHER", n, "R-TRADE-9999"))
            if known is None or missing is None:
                raise AssertionError("contract check failed: no refusal")
            ensure(known.code == "RUN_NOT_FOUND" and missing.code == "RUN_NOT_FOUND")
            ensure(known.detail.replace(RUN, "") == missing.detail.replace("R-TRADE-9999", ""))
        ensure(self._snapshot() == before)

    def test_returned_event_is_a_copy(self) -> None:
        # Sample: Change the body of an event from read_events and from a cancel. Chain stays OK.
        h = self.harness
        running(h)
        before = h.events(RUN)
        h.mutate_returned(RUN, "read_events")
        ensure(h.verify_chain(RUN) is None)
        ensure(h.events(RUN) == before)
        h.mutate_returned(RUN, "request_cancel")
        ensure(h.verify_chain(RUN) is None)
        ensure(h.events(RUN)[-1]["body"] == {"actor": "U-ANA"})


class DigestRuleContract:
    harness: StoreHarness

    def _in_review(self) -> ClaimResult:
        # Sample: W1 writes the intent of lot-1 for R-TRADE-0042. Mark review. State NEEDS_REVIEW.
        h = self.harness
        first = running(h)
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_UNSAFE", 0)
        h.mark_review(RUN, first.generation, "lot-1", "EFFECT_OUTCOME_UNKNOWN")
        return first

    def test_resolve_review_without_evidence_digest_is_accepted(self) -> None:
        # Sample: U-OPS resolves lot-1 with no evidence. The body holds None. A repeat is equal.
        h = self.harness
        self._in_review()
        stored = h.resolve_review(RUN, "lot-1", "CONTINUE", "U-OPS")
        body = last_body(h, "REVIEW_RESOLVED")
        ensure("evidence_digest" in body)
        ensure(body["evidence_digest"] is None)
        count = len(h.events(RUN))
        ensure(h.resolve_review(RUN, "lot-1", "CONTINUE", "U-OPS") == stored)
        ensure(len(h.events(RUN)) == count)

    def test_bad_digest_detail_names_argument_not_value(self) -> None:
        # Sample: Write the intent with the raw key "abc". Get BAD_DIGEST with detail effect_key.
        h = self.harness
        first = running(h)
        before = h.events(RUN)

        def action() -> None:
            h.write_intent(RUN, first.generation, "abc", "MODEL_CALL", 0, raw_key=True)

        error = refusal(action)
        ensure(error is not None and error.code == "BAD_DIGEST")
        ensure(error is not None and error.detail == "effect_key")
        ensure(h.events(RUN) == before)

    def test_resolve_review_evidence_digest_text_and_non_text(self) -> None:
        # Sample: Resolve lot-1 with evidence "abc": BAD_DIGEST. With evidence 7: BAD_ARGUMENT.
        h = self.harness
        self._in_review()
        before = h.events(RUN)
        base = {
            "run_id": RUN,
            "tenant": TENANT,
            "effect_key": "lot-1",
            "decision": "CONTINUE",
            "actor": "U-OPS",
        }
        for value, expected in (("abc", "BAD_DIGEST"), (7, "BAD_ARGUMENT"), (b"x", "BAD_ARGUMENT")):
            code, detail = h.raw_call("resolve_review", {**base, "evidence_digest": value})
            ensure(code == expected)
            ensure("abc" not in detail)
            ensure(h.events(RUN) == before)
        ensure(h.run_state(RUN) == "NEEDS_REVIEW")
        good = digest_of({"evidence": "ticket-77"})
        code, _ = h.raw_call("resolve_review", {**base, "evidence_digest": good})
        ensure(code == "OK")
        ensure(last_body(h, "REVIEW_RESOLVED")["evidence_digest"] == good)

    def test_cancel_sets_flag_on_running_run_and_sweep_ends_it(self) -> None:
        # Sample: U-OPS cancels RUNNING R-TRADE-0042. Flag True. Sweep after 31 s: CANCELLED.
        h = self.harness
        running(h)
        ensure(h.run_info(RUN)["cancel_requested"] is False)
        h.request_cancel(RUN, "U-OPS")
        info = h.run_info(RUN)
        ensure(info["state"] == "RUNNING" and info["cancel_requested"] is True)
        h.advance_clock(31)
        ensure(h.sweep() == [RUN])
        ensure(h.run_state(RUN) == "CANCELLED")

    def test_cancel_flag_survives_review_continue_and_next_claim(self) -> None:
        # Sample: U-OPS cancels, lot-1 goes to review, CONTINUE. W2 claims: RECOVERING, flag True.
        h = self.harness
        first = running(h)
        h.request_cancel(RUN, "U-OPS")
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_UNSAFE", 0)
        h.mark_review(RUN, first.generation, "lot-1", "EFFECT_OUTCOME_UNKNOWN")
        h.resolve_review(RUN, "lot-1", "CONTINUE", "U-OPS")
        info = h.run_info(RUN)
        ensure(info["state"] == "PENDING" and info["cancel_requested"] is True)
        second = claim_one(h, "W2")
        ensure(second.state == "RECOVERING")
        info = h.run_info(RUN)
        ensure(info["state"] == "RECOVERING" and info["cancel_requested"] is True)
        h.end(RUN, second.generation, "CANCELLED", None)
        ensure(h.run_state(RUN) == "CANCELLED")


class StoreContractCases(
    StateContract,
    ClaimContract,
    FenceContract,
    EffectContract,
    CancelContract,
    PayloadContract,
    KeyedDigestContract,
    RetentionContract,
    LogContract,
    ReviewContract,
    TenantContract,
    RepeatContract,
    PayloadRuleContract,
    CodeRuleContract,
    ArgumentContract,
    TypeContract,
    NulContract,
    DigestRuleContract,
    DepthContract,
    PayloadDigestContract,
    GateContract,
    CacheContract,
    ForkContract,
):
    pass
