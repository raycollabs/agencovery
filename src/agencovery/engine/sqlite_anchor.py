from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

from agencovery.engine.anchor import DIGEST_FORMAT, issue_receipt, verify_signature
from agencovery.model import (
    AgencoveryError,
    AnchorReceipt,
    ErrorCode,
    require_digest,
    require_tenant,
)


class SqliteAnchorSink:
    def __init__(self, path: Path, *, signer_id: str, keys: dict[str, bytes], active: str) -> None:
        if (
            not signer_id
            or not active
            or active not in keys
            or any(len(k) < 32 for k in keys.values())
        ):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "invalid anchor configuration")
        self._path = path.resolve()
        self._keys = dict(keys)
        self._active = active
        self._signer = signer_id
        with self._connection() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS audit_receipts ("
                "tenant TEXT NOT NULL, run TEXT NOT NULL, seq INTEGER NOT NULL, "
                "body TEXT NOT NULL, PRIMARY KEY(tenant,run,seq))"
            )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        try:
            with closing(sqlite3.connect(self._path)) as db, db:
                yield db
        except sqlite3.Error:
            raise AgencoveryError(
                ErrorCode.STORE_UNAVAILABLE, "anchor storage unavailable"
            ) from None

    def _read(self, db: sqlite3.Connection, tenant: str, run: str) -> list[AnchorReceipt]:
        rows = db.execute(
            "SELECT seq,body FROM audit_receipts WHERE tenant=? AND run=? ORDER BY seq",
            (tenant, run),
        )
        result: list[AnchorReceipt] = []
        previous = None
        for seq, raw in rows:
            try:
                r = AnchorReceipt(**json.loads(raw))
                ok = (r.tenant_ref, r.run_id, r.seq, r.signer_id, r.prev_receipt_id) == (
                    tenant,
                    run,
                    seq,
                    self._signer,
                    previous,
                )
                status = verify_signature(r, self._keys)
            except (ValueError, TypeError, AgencoveryError):
                raise AgencoveryError(ErrorCode.ANCHOR_MISMATCH, run) from None
            if not ok or not status:
                raise AgencoveryError(ErrorCode.ANCHOR_MISMATCH, run)
            result.append(r)
            previous = r.receipt_id
        return result

    def list_receipts(self, tenant_ref: str, run_id: str) -> list[AnchorReceipt]:
        with self._connection() as db:
            return self._read(db, tenant_ref, run_id)

    def get_receipt(self, tenant_ref: str, run_id: str, seq: int) -> AnchorReceipt | None:
        return next((r for r in self.list_receipts(tenant_ref, run_id) if r.seq == seq), None)

    def append(self, record: dict[str, Any]) -> AnchorReceipt:
        tenant = require_tenant(record["tenantRef"])
        run = str(record["runId"])
        seq = int(record["seq"])
        digest = require_digest(record["chainDigest"])
        if record["digestFormat"] != DIGEST_FORMAT:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "unsupported checkpoint format")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            history = self._read(db, tenant, run)
            for prior in history:
                if prior.seq == seq:
                    if prior.chain_digest != digest:
                        raise AgencoveryError(ErrorCode.ANCHOR_MISMATCH, run)
                    return prior
            if history and history[-1].seq > seq:
                raise AgencoveryError(ErrorCode.ANCHOR_ROLLBACK, run)
            receipt = issue_receipt(
                tenant,
                run,
                seq,
                digest,
                str(record["checkpointAt"]),
                history[-1].receipt_id if history else None,
                self._signer,
                self._active,
                self._keys[self._active],
            )
            db.execute(
                "INSERT INTO audit_receipts VALUES(?,?,?,?)",
                (tenant, run, seq, json.dumps(asdict(receipt))),
            )
            return receipt
