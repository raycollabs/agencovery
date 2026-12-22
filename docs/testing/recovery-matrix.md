# Independent recovery crash and race matrix (R7 / R8)

- `agencovery.testing.fault_matrix.ScriptedTarget` maintains a persisted acceptance ledger outside worker transactions so attempts and accepted operations are counted independently.
- `tests/recovery_matrix/test_recovery_matrix.py`:
  - `G5R7Tests.test_fault_matrix`: covers all 8 boundaries (before intent, after intent before handoff, stale generation before send, callback drop, after acceptance before result write, payload without receipt, receipt commit with lost ack, double reconciliation).
  - `G5R7Tests.test_overlap_unknown`: lease expiry takeover with open unsafe intent yields `NEEDS_REVIEW` and preserves 1 target acceptance.
  - `G5R8Tests`: independent file-backed `SqliteStore` connections synchronized with `threading.Barrier` verify `test_single_claim`, `test_mixed_tenants`, and `test_expired_takeover`.
- CI selector for G0: `pytest tests/recovery_matrix/test_recovery_matrix.py -o "python_classes=Test* ForkTests *Tests"`.
- PostgreSQL concurrent race verification requires `AGENCOVERY_TEST_PG_DSN` and is explicitly reported as skipped when unset.
