import itertools
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
from engine_support import REV, TENANT, Env, make_env
from examples.group_booking.ledger import GroupLedger, trades

from agencovery.engine.group import (
    MAX_ROWS,
    GroupDenied,
    GroupReceipt,
    GroupReconciler,
    GroupState,
    send_group,
)
from agencovery.engine.recovery import RecoveryResult, recover
from agencovery.engine.unknown import resolve_review
from agencovery.model import (
    AgencoveryError,
    Decision,
    DefiniteFailure,
    ErrorCode,
    ProbeResult,
    ProbeStatus,
    RunState,
    digest_of,
)

GROUP = "BATCH-9:1-500"
Change = Callable[[dict[str, Any]], dict[str, Any]]


class LedgerGateway:
    supports_fencing = False

    def __init__(
        self, ledger: GroupLedger, change: Change | None = None, fail: Exception | None = None
    ) -> None:
        # Sample: Book 500 rows in the ledger. Then raise TimeoutError. The receipt is lost.
        self.ledger, self.change, self.fail = ledger, change, fail
        self.sends = 0

    def send(self, ctx: Any, request: Mapping[str, Any], cancel: Any) -> Mapping[str, Any]:
        self.sends += 1
        if isinstance(self.fail, DefiniteFailure):
            raise self.fail
        body = self.ledger.book(ctx.provider_idempotency_key, request["rows"])
        if self.fail is not None:
            raise self.fail
        return self.change(body) if self.change else body


class LedgerProbe:
    def __init__(self, ledger: GroupLedger, change: Change | None = None) -> None:
        # Sample: Ask the ledger for a group. Get FOUND with 500 rows, or UNKNOWN.
        self.ledger, self.change = ledger, change

    def probe(self, effect_key: str, request: dict[str, Any]) -> ProbeResult:
        body = self.ledger.find(effect_key)
        if body is None:
            return ProbeResult(ProbeStatus.UNKNOWN)
        return ProbeResult(ProbeStatus.FOUND, self.change(body) if self.change else body)


class Bench:
    def __init__(self, env: Env, work: Path) -> None:
        # Sample: Take run R-1 and an empty ledger. Each new worker starts 31 s later.
        self.env = env
        self.ledger = GroupLedger(work / "ledger.db")
        self.names = itertools.count(1)

    def worker(self, probe: Any = None) -> RecoveryResult:
        self.env.clock.advance(31)
        found = recover(
            self.env.store,
            tenant=TENANT,
            worker=f"W{next(self.names)}",
            code_revisions=[REV],
            reconciler=probe,
        )
        assert found is not None
        return found


def send(
    worker: RecoveryResult, rows: list[dict[str, Any]], gateway: Any, key: str = GROUP
) -> GroupReceipt:
    assert worker.runner is not None
    return send_group(worker.runner, effect_key=key, target="ledger", rows=rows, gateway=gateway)


def without_row(number: int) -> Change:
    # Sample: Remove row 7 from a reply of 500 rows. Get 499 rows.
    return lambda body: {"rows": [r for i, r in enumerate(body["rows"], 1) if i != number]}


class TestGroup:
    def new_env(self) -> Env:
        # Sample: Make a run on the store of the test. Get an Env with a claimable run.
        return make_env()

    @pytest.fixture
    def bench(self, work: Path) -> Bench:
        return Bench(self.new_env(), work)

    def test_group_receipt_lost(self, bench: Bench) -> None:
        # Sample: The ledger books 500 rows. The receipt is lost. W2 gets 500 results. 1 send.
        gateway = LedgerGateway(bench.ledger, fail=TimeoutError("receipt lost"))
        first = send(bench.worker(), trades(500), gateway)
        assert first.state == GroupState.NEEDS_REVIEW and first.rows == ()
        second = bench.worker(GroupReconciler(LedgerProbe(bench.ledger)))
        receipt = send(second, trades(500), gateway)
        assert receipt.state == GroupState.CONFIRMED
        assert receipt.counts() == {"BOOKED": 500}
        assert bench.ledger.count("booking") == 500
        assert bench.ledger.count("send") == gateway.sends == 1

    def test_group_with_bad_row(self, bench: Bench) -> None:
        # Sample: Row 7 has quantity -5. Get 499 BOOKED and 1 REJECTED. W2 gets an equal receipt.
        gateway = LedgerGateway(bench.ledger)
        first = send(bench.worker(), trades(500, bad=[7]), gateway)
        assert first.state == GroupState.CONFIRMED
        assert first.counts() == {"BOOKED": 499, "REJECTED": 1}
        assert (first.rows[6].key, first.rows[6].state) == ("T-0000007", "REJECTED")
        assert first.rows[6].reason == "quantity must be more than 0"
        assert send(bench.worker(), trades(500, bad=[7]), gateway) == first
        assert gateway.sends == 1

    def test_unknown_group_waits(self, bench: Bench) -> None:
        # Sample: The receipt is lost and the target gives no proof. NEEDS_REVIEW. 1 send.
        gateway = LedgerGateway(bench.ledger, fail=TimeoutError("receipt lost"))
        worker = bench.worker()
        assert send(worker, trades(500), gateway).state == GroupState.NEEDS_REVIEW
        assert send(worker, trades(500), gateway).state == GroupState.NEEDS_REVIEW
        empty = GroupLedger(Path(bench.ledger.path).with_name("empty.db"))
        found = bench.worker(GroupReconciler(LedgerProbe(empty)))
        assert found.run.state == RunState.NEEDS_REVIEW and found.runner is None
        assert gateway.sends == 1

    @pytest.mark.parametrize(
        "change",
        [
            without_row(7),
            lambda b: {"rows": [*b["rows"], b["rows"][0]]},
            lambda b: {"rows": [{**b["rows"][0], "key": "T-OTHER"}, *b["rows"][1:]]},
            lambda b: {"rows": [{"key": r["key"]} for r in b["rows"]]},
            lambda b: {"booked": 500},
        ],
        ids=["missing", "repeated", "other", "no-state", "no-rows"],
    )
    def test_incomplete_reply_waits(self, bench: Bench, change: Change) -> None:
        # Sample: The ledger books 500 rows. The reply has 499. NEEDS_REVIEW. Do not send again.
        gateway = LedgerGateway(bench.ledger, change=change)
        worker = bench.worker()
        first = send(worker, trades(500), gateway)
        assert first.state == GroupState.NEEDS_REVIEW and first.rows == ()
        assert send(worker, trades(500), gateway).state == GroupState.NEEDS_REVIEW
        later = send(bench.worker(GroupReconciler(LedgerProbe(bench.ledger))), trades(500), gateway)
        assert later.counts() == {"BOOKED": 500} and gateway.sends == 1

    def test_incomplete_proof_waits(self, bench: Bench) -> None:
        # Sample: The proof has 499 of 500 rows. The run goes to NEEDS_REVIEW. 1 send.
        gateway = LedgerGateway(bench.ledger, fail=TimeoutError("receipt lost"))
        send(bench.worker(), trades(500), gateway)
        found = bench.worker(GroupReconciler(LedgerProbe(bench.ledger, without_row(500))))
        assert found.run.state == RunState.NEEDS_REVIEW and gateway.sends == 1

    def test_denied_group_is_not_sent_again(self, bench: Bench) -> None:
        # Sample: The target denies the group. W1 and W2 get the same DENIED receipt. 1 send.
        gateway = LedgerGateway(bench.ledger, fail=GroupDenied("account 22214 is closed"))
        first = send(bench.worker(), trades(500), gateway)
        assert first.state == GroupState.DENIED and first.rows == ()
        assert first.reason == "account 22214 is closed"
        assert send(bench.worker(), trades(500), gateway) == first
        assert gateway.sends == 1 and bench.ledger.count("booking") == 0

    def test_failure_before_booking_allows_a_retry(self, bench: Bench) -> None:
        # Sample: The target is busy and books nothing. The second call books 500 rows.
        worker = bench.worker()
        with pytest.raises(DefiniteFailure):
            send(worker, trades(500), LedgerGateway(bench.ledger, fail=DefiniteFailure("busy")))
        receipt = send(worker, trades(500), LedgerGateway(bench.ledger))
        assert receipt.counts() == {"BOOKED": 500}

    @pytest.mark.parametrize(
        "rows",
        [
            [],
            trades(2) + trades(1),
            [{"quantity": 100}],
            [{"key": ""}],
            [{"key": "K" * 129}],
            [{"key": "Bearer abcdef123456"}],
            trades(MAX_ROWS + 1),
        ],
        ids=["empty", "repeated-key", "no-key", "blank-key", "long-key", "secret-key", "many"],
    )
    def test_bad_group_is_refused_before_the_send(
        self, bench: Bench, rows: list[dict[str, Any]]
    ) -> None:
        # Sample: T-0000001 is in the group two times. Raise BAD_ARGUMENT. No send and no intent.
        gateway = LedgerGateway(bench.ledger)
        with pytest.raises(AgencoveryError) as caught:
            send(bench.worker(), rows, gateway)
        assert caught.value.code == ErrorCode.BAD_ARGUMENT
        assert gateway.sends == 0
        assert bench.env.store.read_effects(bench.env.run_id, tenant=TENANT) == []

    def test_same_key_with_other_rows_is_refused(self, bench: Bench) -> None:
        # Sample: Send 500 rows. Send 499 rows with the same key. Raise OPERATION_CONFLICT.
        gateway, worker = LedgerGateway(bench.ledger), bench.worker()
        send(worker, trades(500), gateway)
        with pytest.raises(AgencoveryError) as caught:
            send(worker, trades(499), gateway)
        assert caught.value.code == ErrorCode.OPERATION_CONFLICT and gateway.sends == 1

    def test_group_survives_a_checkpoint(self, bench: Bench) -> None:
        # Sample: Send the group. Take a checkpoint. W2 sends it again. Get the stored receipt.
        from agencovery.engine.checkpoint import Checkpointer

        gateway, worker = LedgerGateway(bench.ledger), bench.worker()
        first = send(worker, trades(500), gateway)
        assert worker.runner is not None
        Checkpointer(worker.runner).take({"done": 1})
        assert send(bench.worker(), trades(500), gateway) == first and gateway.sends == 1

    def waiting(self, bench: Bench) -> tuple[LedgerGateway, str, dict[str, Any]]:
        # Sample: The receipt of 500 rows is lost. No proof. The run waits. Get the effect key.
        gateway = LedgerGateway(bench.ledger, fail=TimeoutError("receipt lost"))
        send(bench.worker(), trades(500), gateway)
        assert bench.worker().run.state == RunState.NEEDS_REVIEW
        key = bench.env.store.read_effects(bench.env.run_id, tenant=TENANT)[0].effect_key
        body = bench.ledger.find(key)
        assert body is not None
        return gateway, key, body

    def answer(self, bench: Bench, key: str, result: dict[str, Any] | None) -> None:
        # Sample: Operator O-7 says HAPPENED and gives the row results.
        resolve_review(
            bench.env.store,
            tenant=TENANT,
            run_id=bench.env.run_id,
            effect_key=key,
            decision=Decision.HAPPENED,
            actor="O-7",
            result=result,
        )

    def test_operator_answer_needs_all_rows(self, bench: Bench) -> None:
        # Sample: O-7 gives 499 rows. BAD_ARGUMENT. The run waits. O-7 gives 500 rows. CONFIRMED.
        gateway, key, body = self.waiting(bench)
        for wrong in (without_row(7)(body), {"booking": "B-77"}, None):
            with pytest.raises(AgencoveryError) as caught:
                self.answer(bench, key, wrong)
            assert caught.value.code == ErrorCode.BAD_ARGUMENT
            assert bench.env.state() == "NEEDS_REVIEW"
        self.answer(bench, key, body)
        receipt = send(bench.worker(), trades(500), gateway)
        assert receipt.state == GroupState.CONFIRMED and receipt.counts() == {"BOOKED": 500}
        assert gateway.sends == 1

    def test_operator_can_deny_the_group(self, bench: Bench) -> None:
        # Sample: O-7 says that the target denied the group. The receipt is DENIED. 1 send.
        gateway, key, _ = self.waiting(bench)
        self.answer(bench, key, {"group": "DENIED", "reason": "account 22214 is closed"})
        receipt = send(bench.worker(), trades(500), gateway)
        assert receipt.state == GroupState.DENIED and gateway.sends == 1

    def test_plain_probe_needs_all_rows(self, bench: Bench) -> None:
        # Sample: A probe with no wrapper proves 499 rows. The run waits. O-7 gives 500 rows.
        gateway = LedgerGateway(bench.ledger, fail=TimeoutError("receipt lost"))
        send(bench.worker(), trades(500), gateway)
        found = bench.worker(LedgerProbe(bench.ledger, without_row(3)))
        assert found.run.state == RunState.NEEDS_REVIEW
        effect = bench.env.store.read_effects(bench.env.run_id, tenant=TENANT)[0]
        self.answer(bench, effect.effect_key, bench.ledger.find(effect.effect_key))
        assert send(bench.worker(), trades(500), gateway).counts() == {"BOOKED": 500}

    def test_open_group_cannot_end_as_succeeded(self, bench: Bench) -> None:
        # Sample: The receipt is lost. End the run as SUCCEEDED. Raise OPEN_INTENT.
        worker = bench.worker()
        send(worker, trades(5), LedgerGateway(bench.ledger, fail=TimeoutError("receipt lost")))
        with pytest.raises(AgencoveryError) as caught:
            worker.lease.store.end(
                worker.lease.run_id,
                worker.lease.generation,
                tenant=TENANT,
                state=RunState.SUCCEEDED,
                code=None,
            )
        assert caught.value.code == ErrorCode.OPEN_INTENT

    def test_incomplete_saved_answer_stops_the_run(self, bench: Bench) -> None:
        # Sample: Another tool saves only a digest as the answer. The run waits. It cannot end.
        gateway, key, _ = self.waiting(bench)
        bench.env.store.resolve_review(
            bench.env.run_id,
            tenant=TENANT,
            effect_key=key,
            decision=Decision.HAPPENED,
            actor="O-7",
            evidence_digest=None,
            result_digest=digest_of("no rows"),
        )
        assert send(bench.worker(), trades(500), gateway).state == GroupState.NEEDS_REVIEW
        assert bench.env.state() == "NEEDS_REVIEW" and gateway.sends == 1

    @pytest.mark.parametrize("bad", ["a\x00b", "bad \ud800 text"], ids=["nul", "surrogate"])
    def test_bad_character_in_a_reason_does_not_block_the_group(
        self, bench: Bench, bad: str
    ) -> None:
        # Sample: The reason of row 3 has a NUL character. 500 rows are CONFIRMED. NUL is replaced.
        def change(body: dict[str, Any]) -> dict[str, Any]:
            rows = [dict(row) for row in body["rows"]]
            rows[2]["reason"] = bad
            rows[3]["state"] = "BOOKED\x00"
            return {"rows": rows}

        receipt = send(bench.worker(), trades(500), LedgerGateway(bench.ledger, change=change))
        assert receipt.state == GroupState.CONFIRMED and len(receipt.rows) == 500
        assert receipt.rows[2].reason == bad.replace("\x00", "\ufffd").replace("\ud800", "\ufffd")
        assert receipt.rows[3].state == "BOOKED\ufffd"

    def test_proof_of_denial_gives_denied(self, bench: Bench) -> None:
        # Sample: The denial is lost. The target proves it. W2 gets DENIED. 1 send.
        class DenialProbe:
            def probe(self, effect_key: str, request: dict[str, Any]) -> ProbeResult:
                raise GroupDenied("account 22214 is closed")

        gateway = LedgerGateway(bench.ledger, fail=TimeoutError("receipt lost"))
        send(bench.worker(), trades(500), gateway)
        receipt = send(bench.worker(GroupReconciler(DenialProbe())), trades(500), gateway)
        assert receipt.state == GroupState.DENIED and gateway.sends == 1

    def test_lost_lease_raises(self, bench: Bench) -> None:
        # Sample: W2 takes the run. W1 sends a group. Raise STALE_GENERATION. No booking.
        old = bench.worker()
        bench.worker()
        with pytest.raises(AgencoveryError) as caught:
            send(old, trades(500), LedgerGateway(bench.ledger))
        assert caught.value.code == ErrorCode.STALE_GENERATION
        assert bench.ledger.count("booking") == 0

    def test_largest_group_is_saved(self, bench: Bench) -> None:
        # Sample: Send 1000 rows with long keys and long reasons. Get 1000 stored results.
        rows = [{"key": f"{n:0128d}"} for n in range(MAX_ROWS)]

        class Refuse:
            supports_fencing = False

            def send(self, ctx: Any, request: Mapping[str, Any], cancel: Any) -> dict[str, Any]:
                state = "S" * 32
                return {
                    "rows": [
                        {"key": r["key"], "state": state, "reason": "R" * 5000}
                        for r in request["rows"]
                    ]
                }

        receipt = send(bench.worker(), rows, Refuse())
        assert receipt.counts() == {"S" * 32: MAX_ROWS}
        assert len(receipt.rows[0].reason) == 200

    def test_other_effects_use_the_same_probe(self) -> None:
        # Sample: An email effect is not a group. The wrapper gives the answer of the inner probe.
        answer = ProbeResult(ProbeStatus.FOUND, {"mail": "E-9"})

        class Mail:
            def probe(self, effect_key: str, request: dict[str, Any]) -> ProbeResult:
                return answer

        assert GroupReconciler(Mail()).probe("K", {"mail": "E-9"}) is answer
