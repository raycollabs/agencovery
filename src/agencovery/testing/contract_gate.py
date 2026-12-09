from __future__ import annotations

from agencovery.model import digest_of
from agencovery.testing.contract_depth import RUN, TENANT, ensure, present, refusal
from agencovery.testing.harness import StoreHarness

D1 = digest_of({"sell": "B-77", "shares": 100})
D2 = digest_of({"sell": "B-77", "shares": 200})
GATE = "G-SELL-B77"
TIMER = "T-OPEN-0900"


def waiting_at_gate(h: StoreHarness, expires_in_s: int | None = None) -> int:
    # Sample: Create R-TRADE-0042. W1 claims it. Open G-SELL-B77 for D1. Return generation 1.
    h.create_run(RUN, TENANT, "rev-a1")
    first = present(h.claim("W1", ["rev-a1"]))
    h.open_gate(RUN, first.generation, GATE, D1, expires_in_s)
    return first.generation


def kinds(h: StoreHarness) -> list[str]:
    return h.event_kinds(RUN)


class GateContract:
    harness: StoreHarness

    def test_open_gate_moves_run_to_waiting(self) -> None:
        # Sample: Open G-SELL-B77 for D1 in RUNNING. State WAITING. Log ends with GATE_OPENED.
        h = self.harness
        waiting_at_gate(h)
        ensure(h.run_state(RUN) == "WAITING")
        ensure(kinds(h)[-1] == "GATE_OPENED")
        ensure(h.verify_chain(RUN) is None)

    def test_decision_for_other_digest_is_refused(self) -> None:
        # Sample: Gate holds D1. Send D2. Raise BAD_ARGUMENT. The run stays WAITING. No event.
        h = self.harness
        waiting_at_gate(h)
        before = len(kinds(h))
        error = refusal(lambda: h.decide_gate(RUN, GATE, D2, "APPROVE", "U-OPS"))
        ensure(error is not None and error.code == "BAD_ARGUMENT")
        ensure(h.run_state(RUN) == "WAITING" and len(kinds(h)) == before)

    def test_decision_moves_run_to_pending_and_recovers(self) -> None:
        # Sample: U-OPS approves D1. State PENDING. W2 claims. Get generation 2 in RECOVERING.
        h = self.harness
        waiting_at_gate(h)
        h.decide_gate(RUN, GATE, D1, "APPROVE", "U-OPS")
        ensure(h.run_state(RUN) == "PENDING")
        second = present(h.claim("W2", ["rev-a1"]))
        ensure((second.generation, second.state) == (2, "RECOVERING"))

    def test_same_decision_twice_returns_first_event(self) -> None:
        # Sample: U-OPS approves D1 two times. Same seq both times. The log has 1 GATE_DECIDED.
        h = self.harness
        waiting_at_gate(h)
        first = h.decide_gate(RUN, GATE, D1, "APPROVE", "U-OPS")
        again = h.decide_gate(RUN, GATE, D1, "APPROVE", "U-OPS")
        ensure(first["seq"] == again["seq"] and first["digest"] == again["digest"])
        ensure(kinds(h).count("GATE_DECIDED") == 1)

    def test_other_decision_after_decision_is_refused(self) -> None:
        # Sample: U-OPS approves D1. U-OPS sends REJECT for D1. Raise ALREADY_RECORDED.
        h = self.harness
        waiting_at_gate(h)
        h.decide_gate(RUN, GATE, D1, "APPROVE", "U-OPS")
        error = refusal(lambda: h.decide_gate(RUN, GATE, D1, "REJECT", "U-OPS"))
        ensure(error is not None and error.code == "ALREADY_RECORDED")

    def test_unknown_gate_is_refused(self) -> None:
        # Sample: Send a decision for G-OTHER. Raise NOT_FOUND. The run stays WAITING.
        h = self.harness
        waiting_at_gate(h)
        error = refusal(lambda: h.decide_gate(RUN, "G-OTHER", D1, "APPROVE", "U-OPS"))
        ensure(error is not None and error.code == "NOT_FOUND")
        ensure(h.run_state(RUN) == "WAITING")

    def test_decision_of_other_tenant_is_refused(self) -> None:
        # Sample: T-OTHER sends APPROVE for a gate of T-ACME. Raise RUN_NOT_FOUND.
        h = self.harness
        waiting_at_gate(h)
        error = refusal(lambda: h.decide_gate(RUN, GATE, D1, "APPROVE", "U-X", tenant="T-OTHER"))
        ensure(error is not None and error.code == "RUN_NOT_FOUND")

    def test_duplicate_gate_id_is_refused(self) -> None:
        # Sample: Open G-SELL-B77, decide, claim, open G-SELL-B77 again. Raise ALREADY_RECORDED.
        h = self.harness
        waiting_at_gate(h)
        h.decide_gate(RUN, GATE, D1, "APPROVE", "U-OPS")
        second = present(h.claim("W2", ["rev-a1"]))
        h.append_engine_event(RUN, second.generation, "RESUMED", {})
        error = refusal(lambda: h.open_gate(RUN, second.generation, GATE, D1))
        ensure(error is not None and error.code == "ALREADY_RECORDED")

    def test_gate_with_open_intent_is_refused(self) -> None:
        # Sample: Intent lot-1 has no receipt. Open a gate. Raise OPEN_INTENT. State RUNNING.
        h = self.harness
        h.create_run(RUN, TENANT, "rev-a1")
        first = present(h.claim("W1", ["rev-a1"]))
        h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0)
        error = refusal(lambda: h.open_gate(RUN, first.generation, GATE, D1))
        ensure(error is not None and error.code == "OPEN_INTENT")
        ensure(h.run_state(RUN) == "RUNNING")

    def test_open_gate_with_stale_generation_is_refused(self) -> None:
        # Sample: W1 holds generation 1. W2 claims after the lease. W1 opens a gate. Get STALE.
        h = self.harness
        h.create_run(RUN, TENANT, "rev-a1")
        first = present(h.claim("W1", ["rev-a1"]))
        h.advance_clock(31)
        present(h.claim("W2", ["rev-a1"]))
        error = refusal(lambda: h.open_gate(RUN, first.generation, GATE, D1))
        ensure(error is not None and error.code == "STALE_GENERATION")

    def test_waiting_run_is_not_claimed_or_swept(self) -> None:
        # Sample: Run waits at a gate for 1 day. Claim gets none. Sweep gets none.
        h = self.harness
        waiting_at_gate(h)
        h.advance_clock(86_400)
        ensure(h.claim("W2", ["rev-a1"]) is None)
        ensure(h.sweep() == [])
        ensure(h.run_state(RUN) == "WAITING")

    def test_cancel_ends_waiting_run(self) -> None:
        # Sample: U-ANA cancels a run at a gate. State CANCELLED.
        h = self.harness
        waiting_at_gate(h)
        h.request_cancel(RUN, "U-ANA")
        ensure(h.run_state(RUN) == "CANCELLED")

    def test_gate_expires_to_expired_state(self) -> None:
        # Sample: Gate expires in 3600 s. Advance 3601 s. Expire. Get the pair. State EXPIRED.
        h = self.harness
        waiting_at_gate(h, expires_in_s=3600)
        ensure(h.expire_due_gates() == [])
        h.advance_clock(3601)
        ensure(h.expire_due_gates() == [(RUN, GATE)])
        ensure(h.run_state(RUN) == "EXPIRED" and kinds(h)[-1] == "ENDED")
        ensure(h.expire_due_gates() == [])

    def test_decided_gate_does_not_expire(self) -> None:
        # Sample: U-OPS approves before expiry. Advance 3601 s. Expire gets none. State PENDING.
        h = self.harness
        waiting_at_gate(h, expires_in_s=3600)
        h.decide_gate(RUN, GATE, D1, "APPROVE", "U-OPS")
        h.advance_clock(3601)
        ensure(h.expire_due_gates() == [])
        ensure(h.run_state(RUN) == "PENDING")

    def test_late_decision_after_expiry_is_refused(self) -> None:
        # Sample: Gate is EXPIRED. U-OPS sends APPROVE for D1. Raise ILLEGAL_TRANSITION.
        h = self.harness
        waiting_at_gate(h, expires_in_s=60)
        h.advance_clock(61)
        h.expire_due_gates()
        error = refusal(lambda: h.decide_gate(RUN, GATE, D1, "APPROVE", "U-OPS"))
        ensure(error is not None and error.code == "ILLEGAL_TRANSITION")

    def test_timer_moves_run_to_waiting(self) -> None:
        # Sample: Set T-OPEN-0900 to fire in 60 s. State WAITING. Log ends with TIMER_SET.
        h = self.harness
        h.create_run(RUN, TENANT, "rev-a1")
        first = present(h.claim("W1", ["rev-a1"]))
        h.set_timer(RUN, first.generation, TIMER, 60)
        ensure(h.run_state(RUN) == "WAITING" and kinds(h)[-1] == "TIMER_SET")

    def test_timer_fires_once(self) -> None:
        # Sample: Timer due in 60 s. Advance 61 s. Fire gets 1 pair. Fire again gets none.
        h = self.harness
        h.create_run(RUN, TENANT, "rev-a1")
        first = present(h.claim("W1", ["rev-a1"]))
        h.set_timer(RUN, first.generation, TIMER, 60)
        ensure(h.fire_due_timers() == [])
        h.advance_clock(61)
        ensure(h.fire_due_timers() == [(RUN, TIMER)])
        ensure(h.fire_due_timers() == [])
        ensure(kinds(h).count("TIMER_FIRED") == 1 and h.run_state(RUN) == "PENDING")
        ensure(h.verify_chain(RUN) is None)

    def test_fired_timer_does_not_fire_again_at_later_gate(self) -> None:
        # Sample: Timer fires. W2 claims and opens a gate. Advance 1 day. Fire gets none.
        h = self.harness
        h.create_run(RUN, TENANT, "rev-a1")
        first = present(h.claim("W1", ["rev-a1"]))
        h.set_timer(RUN, first.generation, TIMER, 60)
        h.advance_clock(61)
        h.fire_due_timers()
        second = present(h.claim("W2", ["rev-a1"]))
        h.append_engine_event(RUN, second.generation, "RESUMED", {})
        h.open_gate(RUN, second.generation, GATE, D1)
        h.advance_clock(86_400)
        ensure(h.fire_due_timers() == [])
        ensure(h.run_state(RUN) == "WAITING")

    def test_duplicate_timer_id_is_refused(self) -> None:
        # Sample: Timer T-OPEN-0900 fired. W2 sets T-OPEN-0900 again. Raise ALREADY_RECORDED.
        h = self.harness
        h.create_run(RUN, TENANT, "rev-a1")
        first = present(h.claim("W1", ["rev-a1"]))
        h.set_timer(RUN, first.generation, TIMER, 60)
        h.advance_clock(61)
        h.fire_due_timers()
        second = present(h.claim("W2", ["rev-a1"]))
        h.append_engine_event(RUN, second.generation, "RESUMED", {})
        error = refusal(lambda: h.set_timer(RUN, second.generation, TIMER, 60))
        ensure(error is not None and error.code == "ALREADY_RECORDED")
