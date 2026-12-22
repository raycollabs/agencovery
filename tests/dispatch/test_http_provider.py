from __future__ import annotations

import time
from pathlib import Path

import pytest

from agencovery.engine.effects import EffectResult, EffectRunner
from agencovery.engine.fold import FoldView, fold
from agencovery.engine.http_provider import (
    HttpProviderClient,
    HttpProviderReconciler,
    LocalHttpProviderServer,
)
from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.reconciliation import stable_reservation_key
from agencovery.engine.unknown import UnknownPolicy, resolve_open_intents
from agencovery.model import (
    AgencoveryError,
    Decision,
    DispatchContext,
    EffectClass,
    ErrorCode,
    RunState,
    digest_of,
)
from agencovery.store.sqlite import SqliteStore
from agencovery.testing.clock import FileClock

REV = "rev-g11-http"


def _ctx(
    run_id: str, op_key: str, resource: str, gen: int, body: dict[str, object]
) -> DispatchContext:
    return DispatchContext(
        tenant="T-ACME",
        run_id=run_id,
        operation_id=op_key,
        effect_key=digest_of([resource, "step"]),
        provider_idempotency_key=op_key,
        resource=resource,
        operation="execute",
        input_identity_digest=digest_of(body),
        generation=gen,
        attempt=1,
        fencing_supported=True,
    )


class G11HttpProviderTests:
    def test_r31_lost_receipt_and_restart(self, tmp_path: Path) -> None:
        # Sample: Start local HTTP fixture. Drop R31 receipt after accept. Reopen SQLite.
        # Sample: Probe via GET. Check 1 accepted effect, HAPPENED, and 0 extra POSTs.
        srv = LocalHttpProviderServer()
        try:
            client = HttpProviderClient(srv.base_url)
            body: dict[str, object] = {"reservation_id": "R31", "qty": 1}
            op_key = stable_reservation_key("T-ACME", "R31", body)
            srv.fail_next_receipt(op_key)
            db = str(tmp_path / "r31_http.db")
            clk = FileClock(tmp_path / "clk")
            t0 = time.monotonic()

            s1 = SqliteStore(db, clk)
            try:
                rid = s1.create_run(
                    tenant="T-ACME",
                    request_key="R31-HTTP",
                    spec_digest=digest_of(body),
                    pins={},
                    code_revision=REV,
                    max_micro_usd=100_000,
                    requester="req",
                    principal="prin",
                )
                claim = s1.claim(tenant="T-ACME", worker="W1", code_revisions=[REV])
                assert claim is not None
                lease1 = LeaseKeeper(s1, tenant="T-ACME", run_id=rid, generation=1)
                runner1 = EffectRunner(lease1)
                with pytest.raises(TimeoutError):
                    runner1.run_effect(
                        step="reserve-R31",
                        safety_class=EffectClass.EXTERNAL_UNSAFE,
                        request={**body, "operation_id": op_key},
                        call=lambda _k: EffectResult(
                            client.submit(_ctx(rid, op_key, "reservations/R31", 1, body), body)
                        ),
                    )
            finally:
                s1.close()

            assert srv.accepted == 1 and srv.attempts == 1
            clk.advance(60)
            s2 = SqliteStore(db, clk)
            try:
                c2 = s2.claim(tenant="T-ACME", worker="W2", code_revisions=[REV])
                assert c2 is not None and c2.run.generation == 2
                lease2 = LeaseKeeper(s2, tenant="T-ACME", run_id=rid, generation=2)
                view = fold(rid, s2.read_events(rid, tenant="T-ACME"), FoldView(rid))
                out = resolve_open_intents(
                    lease2,
                    view,
                    UnknownPolicy(require_definitive_not_found=True),
                    HttpProviderReconciler(client),
                )
                assert len(out.resolved) == 1
                assert s2.read_effects(rid, tenant="T-ACME")[0].decision is Decision.HAPPENED
                assert srv.accepted == 1 and srv.attempts == 1
                assert (time.monotonic() - t0) >= 0.0
            finally:
                s2.close()
        finally:
            srv.close()

    def test_trade_self_match_ambiguous_lookup(self, tmp_path: Path) -> None:
        # Sample: Submit fictional trade with self-match check. Set lookup ambiguous.
        # Sample: Recover. Check NEEDS_REVIEW, 1 accepted effect, and 0 follow-up POSTs.
        srv = LocalHttpProviderServer()
        try:
            client = HttpProviderClient(srv.base_url)
            body: dict[str, object] = {"trade_id": "TR-SMP-1", "self_match_prevent": True}
            op_key = stable_reservation_key("T-ACME", "TR-SMP-1", body)
            srv.fail_next_receipt(op_key)
            srv.set_lookup_mode("ambiguous")
            store = SqliteStore(str(tmp_path / "trade.db"), FileClock(tmp_path / "clk"))
            try:
                rid = store.create_run(
                    tenant="T-ACME",
                    request_key="TR-SMP-1",
                    spec_digest=digest_of(body),
                    pins={},
                    code_revision=REV,
                    max_micro_usd=100_000,
                    requester="req",
                    principal="prin",
                )
                claim = store.claim(tenant="T-ACME", worker="W1", code_revisions=[REV])
                assert claim is not None
                lease = LeaseKeeper(store, tenant="T-ACME", run_id=rid, generation=1)
                with pytest.raises(TimeoutError):
                    EffectRunner(lease).run_effect(
                        step="trade-smp",
                        safety_class=EffectClass.EXTERNAL_UNSAFE,
                        request={**body, "operation_id": op_key},
                        call=lambda _k: EffectResult(
                            client.submit(_ctx(rid, op_key, "trades/TR-SMP-1", 1, body), body)
                        ),
                    )
                view = fold(rid, store.read_events(rid, tenant="T-ACME"), FoldView(rid))
                out = resolve_open_intents(
                    lease,
                    view,
                    UnknownPolicy(require_definitive_not_found=True),
                    HttpProviderReconciler(client),
                )
                assert out.review_code is ErrorCode.EFFECT_OUTCOME_UNKNOWN
                assert store.get_run(rid, tenant="T-ACME").state is RunState.NEEDS_REVIEW
                assert srv.accepted == 1 and srv.attempts == 1
            finally:
                store.close()
        finally:
            srv.close()

    def test_inventory_idempotency_expiry_and_stale_gen(self, tmp_path: Path) -> None:
        # Sample: Advance inventory fulfillment to gen 2. Submit gen 1 -> STALE_GENERATION.
        # Sample: Accept gen 2, expire key, probe -> UNKNOWN (NEEDS_REVIEW).
        srv = LocalHttpProviderServer()
        try:
            client = HttpProviderClient(srv.base_url)
            body: dict[str, object] = {"sku": "INV-9", "qty": 3}
            op_key = stable_reservation_key("T-ACME", "INV-9", body)
            srv.advance_generation("R-INV", 2)
            with pytest.raises(AgencoveryError) as exc:
                client.submit(_ctx("R-INV", op_key, "inventory/INV-9", 1, body), body)
            assert exc.value.code is ErrorCode.STALE_GENERATION
            assert srv.accepted == 0

            res = client.submit(_ctx("R-INV", op_key, "inventory/INV-9", 2, body), body)
            assert res["status"] == "accepted" and srv.accepted == 1
            srv.expire_key(op_key)
            with pytest.raises(TimeoutError):
                client.submit(_ctx("R-INV", op_key, "inventory/INV-9", 2, body), body)
            assert srv.accepted == 1
            probe = client.lookup(op_key)
            assert probe.status.value == "UNKNOWN"
        finally:
            srv.close()
