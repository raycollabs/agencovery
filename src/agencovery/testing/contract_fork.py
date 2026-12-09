from __future__ import annotations

from agencovery.testing.contract_depth import RUN, TENANT, ensure, present, refusal
from agencovery.testing.harness import StoreHarness

FORK = "R-TRADE-0042-F1"
REV = "rev-a1"


def parent_with_checkpoint(h: StoreHarness) -> int:
    # Sample: Run R-TRADE-0042 books lot-1, then checkpoints. Return the checkpoint seq 5.
    h.create_run(RUN, TENANT, REV)
    first = present(h.claim("W1", [REV]))
    h.write_intent(RUN, first.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0)
    h.write_receipt(RUN, first.generation, "lot-1", {"booking": "B-77", "shares": 100})
    h.checkpoint(RUN, first.generation, b"lot-1 booked")
    info = h.checkpoint_info(RUN)
    ensure(info is not None)
    return int((info or {})["seq"])


def kinds_of(h: StoreHarness, run_id: str) -> list[str]:
    return h.event_kinds(run_id)


class ForkContract:
    harness: StoreHarness

    def test_fork_starts_pending_with_the_parent_checkpoint(self) -> None:
        # Sample: Fork R-TRADE-0042 at its checkpoint. PENDING. Same state digest. Chain is good.
        h = self.harness
        cut = parent_with_checkpoint(h)
        h.fork_run(RUN, cut, FORK)
        ensure(h.run_state(FORK) == "PENDING")
        mine, theirs = h.checkpoint_info(FORK), h.checkpoint_info(RUN)
        ensure(mine is not None and theirs is not None)
        for name in ("state_digest", "state_payload_digest", "workspace_digest", "blob_digest"):
            ensure((mine or {})[name] == (theirs or {})[name])
        ensure(h.verify_chain(FORK) is None)

    def test_fork_log_names_parent_and_cut_point(self) -> None:
        # Sample: Fork at seq 5. Event 1 holds the parent ID and fork_seq 5. Event 2 is CHECKPOINT.
        h = self.harness
        cut = parent_with_checkpoint(h)
        h.fork_run(RUN, cut, FORK)
        first = h.events(FORK)[0]
        ensure(first["kind"] == "RUN_CREATED")
        ensure(first["body"]["parent_run_id"] == h.store_run_id(RUN))
        ensure(first["body"]["fork_seq"] == cut)
        ensure(kinds_of(h, FORK) == ["RUN_CREATED", "CHECKPOINT"])

    def test_fork_does_not_copy_events_after_the_cut(self) -> None:
        # Sample: Parent writes lot-2 after the cut. The fork log has 2 events and no effects.
        h = self.harness
        cut = parent_with_checkpoint(h)
        h.fork_run(RUN, cut, FORK)
        h.write_intent(RUN, 1, "lot-2", "EXTERNAL_IDEMPOTENT", 0)
        ensure(len(h.events(FORK)) == 2)
        ensure(h.read_effects(FORK) == [])

    def test_fork_has_its_own_run_id_and_effect_keys(self) -> None:
        # Sample: Parent has lot-1 as RECEIPTED. The fork has no effect. Its run ID differs.
        h = self.harness
        cut = parent_with_checkpoint(h)
        h.fork_run(RUN, cut, FORK)
        ensure(h.store_run_id(FORK) != h.store_run_id(RUN))
        ensure(len(h.read_effects(RUN)) == 1 and h.read_effects(FORK) == [])

    def test_fork_claim_runs_it_from_generation_one(self) -> None:
        # Sample: Fork R-TRADE-0042. W2 claims the fork. Get generation 1, RECOVERING.
        h = self.harness
        cut = parent_with_checkpoint(h)
        h.fork_run(RUN, cut, FORK)
        got = present(h.claim("W2", [REV]))
        ensure(got.run_id == FORK and got.generation == 1)
        ensure(got.state == "RECOVERING")
        ensure(h.run_state(RUN) == "RUNNING")
        h.write_intent(FORK, got.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0)
        ensure(len(h.read_effects(FORK)) == 1 and len(h.read_effects(RUN)) == 1)

    def test_pin_override_writes_pin_changed_with_old_and_new(self) -> None:
        # Sample: Fork with scripted-2. PIN_CHANGED event 3 shows old scripted-1 and new scripted-2.
        h = self.harness
        cut = parent_with_checkpoint(h)
        h.fork_run(RUN, cut, FORK, pins={"model": "scripted-2"})
        ensure(h.run_pins(FORK) == {"model": "scripted-2"})
        ensure(h.run_pins(RUN) == {"model": "scripted-1"})
        event = h.events(FORK)[2]
        ensure(event["kind"] == "PIN_CHANGED")
        ensure(event["body"] == {"old": {"model": "scripted-1"}, "new": {"model": "scripted-2"}})

    def test_same_pin_value_writes_no_pin_changed(self) -> None:
        # Sample: Fork with model scripted-1 (no change). The log has 2 events.
        h = self.harness
        cut = parent_with_checkpoint(h)
        h.fork_run(RUN, cut, FORK, pins={"model": "scripted-1"})
        ensure(kinds_of(h, FORK) == ["RUN_CREATED", "CHECKPOINT"])

    def test_fork_has_its_own_budget(self) -> None:
        # Sample: Fork with cap 5000. The fork charged total is 0 and the parent keeps its own.
        h = self.harness
        cut = parent_with_checkpoint(h)
        h.fork_run(RUN, cut, FORK, max_micro_usd=5000)
        info = h.run_info(FORK)
        ensure(info["reserved_micro_usd"] == 0 and info["charged_micro_usd"] == 0)

    def test_fork_of_ended_parent_is_allowed(self) -> None:
        # Sample: End R-TRADE-0042 as SUCCEEDED. Fork at its checkpoint. The fork is PENDING.
        h = self.harness
        cut = parent_with_checkpoint(h)
        h.end(RUN, 1, "SUCCEEDED", None)
        h.fork_run(RUN, cut, FORK)
        ensure(h.run_state(FORK) == "PENDING" and h.run_state(RUN) == "SUCCEEDED")

    def test_same_request_twice_returns_one_fork(self) -> None:
        # Sample: Fork with the same key two times. The log keeps 2 events. No second run.
        h = self.harness
        cut = parent_with_checkpoint(h)
        h.fork_run(RUN, cut, FORK, pins={"model": "scripted-2"})
        before = h.store_run_id(FORK)
        h.fork_run(RUN, cut, FORK, pins={"model": "scripted-2"})
        ensure(h.store_run_id(FORK) == before)
        ensure(len(h.events(FORK)) == 3)

    def test_same_request_with_other_pins_is_refused(self) -> None:
        # Sample: Fork with scripted-2. Send the same key with scripted-3. Raise ALREADY_RECORDED.
        h = self.harness
        cut = parent_with_checkpoint(h)
        h.fork_run(RUN, cut, FORK, pins={"model": "scripted-2"})
        error = refusal(lambda: h.fork_run(RUN, cut, FORK, pins={"model": "scripted-3"}))
        ensure(error is not None and error.code == "ALREADY_RECORDED")

    def test_unknown_checkpoint_is_refused(self) -> None:
        # Sample: Fork at seq 99. Raise NOT_FOUND. No fork run exists.
        h = self.harness
        parent_with_checkpoint(h)
        error = refusal(lambda: h.fork_run(RUN, 99, FORK))
        ensure(error is not None and error.code == "NOT_FOUND")

    def test_fork_at_a_seq_that_is_not_a_checkpoint_is_refused(self) -> None:
        # Sample: Seq 2 is CLAIMED, not CHECKPOINT. Fork at seq 2. Raise NOT_FOUND.
        h = self.harness
        parent_with_checkpoint(h)
        error = refusal(lambda: h.fork_run(RUN, 2, FORK))
        ensure(error is not None and error.code == "NOT_FOUND")

    def test_fork_of_other_tenant_is_refused(self) -> None:
        # Sample: T-OTHER forks a run of T-ACME. Raise RUN_NOT_FOUND.
        h = self.harness
        cut = parent_with_checkpoint(h)
        error = refusal(lambda: h.fork_run(RUN, cut, FORK, tenant="T-OTHER"))
        ensure(error is not None and error.code == "RUN_NOT_FOUND")

    def test_fork_of_unknown_run_is_refused(self) -> None:
        # Sample: Fork R-NONE. Raise RUN_NOT_FOUND.
        h = self.harness
        error = refusal(lambda: h.fork_run("R-NONE", 1, FORK, tenant=TENANT))
        ensure(error is not None and error.code == "RUN_NOT_FOUND")

    def test_fork_of_a_fork_names_its_direct_parent(self) -> None:
        # Sample: Fork F1 of R-TRADE-0042. Claim F1, checkpoint, fork F2. Event 1 of F2 names F1.
        h = self.harness
        cut = parent_with_checkpoint(h)
        h.fork_run(RUN, cut, FORK)
        got = present(h.claim("W2", [REV]))
        h.checkpoint(FORK, got.generation, b"fork step")
        info = h.checkpoint_info(FORK)
        ensure(info is not None)
        h.fork_run(FORK, int((info or {})["seq"]), "R-TRADE-0042-F2")
        body = h.events("R-TRADE-0042-F2")[0]["body"]
        ensure(body["parent_run_id"] == h.store_run_id(FORK))
