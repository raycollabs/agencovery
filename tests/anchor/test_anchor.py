from datetime import UTC, datetime

from agencovery.engine.anchor import AnchorCoordinator, FakeAnchorSink, verify_anchor
from agencovery.model import AnchorStatus, digest_of


class G6R6Tests:
    def test_anchored_history(self) -> None:
        # Sample: Anchor sequence 40. Present a changed prefix at 40. Check a verification failure.
        sink = FakeAnchorSink()
        coord = AnchorCoordinator(sink, cadence_events=40, max_unanchored_interval=40)
        d40 = digest_of({"seq": 40, "state": "ok"})
        now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)
        receipt = coord.maybe_checkpoint(
            tenant_ref="T-ACME", run_id="R-1", seq=40, chain_digest=d40, now=now
        )
        assert receipt is not None
        ok = verify_anchor(
            sink,
            tenant_ref="T-ACME",
            run_id="R-1",
            seq=40,
            local_chain_digest=d40,
            keys=sink.keys,
        )
        assert ok.status is AnchorStatus.ANCHORED

        tampered = digest_of({"seq": 40, "state": "tampered"})
        bad = verify_anchor(
            sink,
            tenant_ref="T-ACME",
            run_id="R-1",
            seq=40,
            local_chain_digest=tampered,
            keys=sink.keys,
        )
        assert bad.status is AnchorStatus.ANCHOR_MISMATCH

    def test_anchor_gap(self) -> None:
        # Sample: Remove the receipt for sequence 40. Verify the run. Check ANCHOR_MISSING.
        sink = FakeAnchorSink()
        coord = AnchorCoordinator(sink, cadence_events=40, max_unanchored_interval=40)
        d40 = digest_of({"seq": 40})
        now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)
        assert (
            coord.maybe_checkpoint(
                tenant_ref="T-ACME", run_id="R-1", seq=40, chain_digest=d40, now=now
            )
            is not None
        )
        sink.delete_receipt_for_test("T-ACME", "R-1", 40)
        res = verify_anchor(
            sink, tenant_ref="T-ACME", run_id="R-1", seq=40, local_chain_digest=d40
        )
        assert res.status is AnchorStatus.ANCHOR_MISSING

    def test_anchor_outage(self) -> None:
        # Sample: Stop the sink for two intervals. Check a stale alert and no claim of current coverage.
        sink = FakeAnchorSink()
        sink.set_offline(True)
        coord = AnchorCoordinator(sink, cadence_events=40, max_unanchored_interval=40)
        now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)
        assert (
            coord.maybe_checkpoint(
                tenant_ref="T-ACME",
                run_id="R-1",
                seq=40,
                chain_digest=digest_of({"seq": 40}),
                now=now,
            )
            is None
        )
        assert (
            coord.maybe_checkpoint(
                tenant_ref="T-ACME",
                run_id="R-1",
                seq=80,
                chain_digest=digest_of({"seq": 80}),
                now=now,
            )
            is None
        )
        assert coord.check_coverage("T-ACME", "R-1", 80) is AnchorStatus.ANCHOR_STALE
        assert any(status is AnchorStatus.ANCHOR_STALE for _, _, status, _ in coord.alerts)
