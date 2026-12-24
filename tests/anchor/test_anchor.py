import secrets
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agencovery.engine.anchor import AnchorCoordinator, FakeAnchorSink, verify_anchor
from agencovery.engine.sqlite_anchor import SqliteAnchorSink
from agencovery.model import AgencoveryError, AnchorStatus, ErrorCode, digest_of


class G6R6Tests:
    def test_anchor(self, tmp_path: Path) -> None:
        # Sample: Restart at 4. Rotate the key at 8. Change receipt 4. Check rejection.
        path = tmp_path / "audit.db"
        keys = {"a": secrets.token_bytes(32), "b": secrets.token_bytes(32)}
        for seq, version in ((4, "a"), (8, "b")):
            sink = SqliteAnchorSink(path, signer_id="audit", keys=keys, active=version)
            coord = AnchorCoordinator(sink, cadence_events=4)
            receipt = coord.maybe_checkpoint(
                tenant_ref="T-ACME",
                run_id="R-1",
                seq=seq,
                chain_digest=digest_of({"seq": seq}),
                now=datetime.now(UTC),
            )
            assert receipt and receipt.key_version == version
        assert len(sink.list_receipts("T-ACME", "R-1")) == 2
        assert not sink.list_receipts("T-BETA", "R-1")
        db = sqlite3.connect(path)
        try:
            with db:
                db.execute(
                    "UPDATE audit_receipts SET body=replace(body,'audit','other') WHERE seq=4"
                )
        finally:
            db.close()
        with pytest.raises(AgencoveryError) as exc:
            sink.list_receipts("T-ACME", "R-1")
        assert exc.value.code == ErrorCode.ANCHOR_MISMATCH

    def test_rollback(self) -> None:
        # Sample: Save 8. Verify without a key. Refuse a terminal checkpoint at 4.
        sink = FakeAnchorSink()
        coord = AnchorCoordinator(sink)
        digest = digest_of({"seq": 8})
        now = datetime.now(UTC)
        coord.maybe_checkpoint(
            tenant_ref="T-ACME", run_id="R-1", seq=8, chain_digest=digest, now=now, terminal=True
        )
        check = verify_anchor(
            sink, tenant_ref="T-ACME", run_id="R-1", seq=8, local_chain_digest=digest
        )
        assert check.status == AnchorStatus.ANCHOR_UNVERIFIED
        assert coord.check_coverage("T-ACME", "R-1", 4) == AnchorStatus.ANCHOR_ROLLBACK
        with pytest.raises(AgencoveryError) as exc:
            coord.maybe_checkpoint(
                tenant_ref="T-ACME",
                run_id="R-1",
                seq=4,
                chain_digest=digest,
                now=now,
                terminal=True,
            )
        assert exc.value.code == ErrorCode.ANCHOR_ROLLBACK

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
        res = verify_anchor(sink, tenant_ref="T-ACME", run_id="R-1", seq=40, local_chain_digest=d40)
        assert res.status is AnchorStatus.ANCHOR_MISSING

    def test_anchor_outage(self) -> None:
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
