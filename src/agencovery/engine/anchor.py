from __future__ import annotations

import hashlib
import hmac
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from agencovery.model import (
    AgencoveryError,
    AnchorReceipt,
    AnchorStatus,
    ErrorCode,
    canonical_json,
    require_digest,
    require_tenant,
)
from agencovery.model.digest import rfc3339
from agencovery.ports.anchor import AnchorSink

DIGEST_FORMAT = "sha256-chain-v1"


def _sign(secret: bytes, payload: dict[str, Any]) -> str:
    return hmac.new(secret, canonical_json(payload), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class AnchorVerification:
    status: AnchorStatus
    run_id: str
    seq: int | None
    detail: str = ""
    receipt: AnchorReceipt | None = None


@dataclass
class FakeAnchorSink:
    # Independent append-only audit sink with separate key management and rotation.
    signer_id: str = "fake-anchor-kms"
    keys: dict[str, bytes] = field(default_factory=lambda: {"v1": b"fake-anchor-secret-key-v1"})
    active_key_version: str = "v1"
    offline: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _receipts: dict[tuple[str, str, int], AnchorReceipt] = field(default_factory=dict)
    _latest_seq: dict[tuple[str, str], int] = field(default_factory=dict)
    _latest_id: dict[tuple[str, str], str] = field(default_factory=dict)

    def rotate_key(self, version: str, secret: bytes) -> None:
        with self._lock:
            self.keys[version] = secret
            self.active_key_version = version

    def set_offline(self, offline: bool) -> None:
        with self._lock:
            self.offline = offline

    def delete_receipt_for_test(self, tenant_ref: str, run_id: str, seq: int) -> None:
        with self._lock:
            self._receipts.pop((tenant_ref, run_id, seq), None)

    def append(self, record: dict[str, Any]) -> AnchorReceipt:
        with self._lock:
            if self.offline:
                raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "anchor sink offline")
            tenant = require_tenant(record["tenantRef"])
            run_id = str(record["runId"])
            seq = int(record["seq"])
            chain_digest = require_digest(record["chainDigest"])
            checkpoint_at = str(record["checkpointAt"])
            key = (tenant, run_id, seq)
            existing = self._receipts.get(key)
            if existing is not None:
                if existing.chain_digest != chain_digest:
                    raise AgencoveryError(
                        ErrorCode.ANCHOR_MISMATCH, f"conflicting digest for {run_id}@{seq}"
                    )
                return existing
            run_key = (tenant, run_id)
            prev_seq = self._latest_seq.get(run_key, -1)
            if seq <= prev_seq:
                raise AgencoveryError(
                    ErrorCode.ANCHOR_ROLLBACK, f"seq {seq} <= anchored seq {prev_seq}"
                )
            prev_id = self._latest_id.get(run_key)
            kv = self.active_key_version
            secret = self.keys[kv]
            receipt_id = f"anc_{run_id}_{seq}"
            body = {
                "tenantRef": tenant,
                "runId": run_id,
                "seq": seq,
                "chainDigest": chain_digest,
                "digestFormat": DIGEST_FORMAT,
                "checkpointAt": checkpoint_at,
                "prevReceiptId": prev_id,
                "receiptId": receipt_id,
                "signerId": self.signer_id,
                "keyVersion": kv,
            }
            sig = _sign(secret, body)
            receipt = AnchorReceipt(
                tenant_ref=tenant,
                run_id=run_id,
                seq=seq,
                chain_digest=chain_digest,
                digest_format=DIGEST_FORMAT,
                checkpoint_at=checkpoint_at,
                prev_receipt_id=prev_id,
                receipt_id=receipt_id,
                signer_id=self.signer_id,
                key_version=kv,
                signature=sig,
            )
            self._receipts[key] = receipt
            self._latest_seq[run_key] = seq
            self._latest_id[run_key] = receipt_id
            return receipt

    def get_receipt(self, tenant_ref: str, run_id: str, seq: int) -> AnchorReceipt | None:
        with self._lock:
            return self._receipts.get((tenant_ref, run_id, seq))

    def list_receipts(self, tenant_ref: str, run_id: str) -> list[AnchorReceipt]:
        with self._lock:
            rows = [
                r for (t, rid, _), r in self._receipts.items() if t == tenant_ref and rid == run_id
            ]
            return sorted(rows, key=lambda r: r.seq)


class AnchorCoordinator:
    # Emits periodic and terminal audit checkpoints without holding a DB transaction open.
    def __init__(
        self,
        sink: AnchorSink,
        *,
        cadence_events: int = 40,
        max_unanchored_interval: int = 40,
    ) -> None:
        self._sink = sink
        self.cadence_events = cadence_events
        self.max_unanchored_interval = max_unanchored_interval
        self.last_anchored_seq: dict[tuple[str, str], int] = {}
        self.alerts: list[tuple[str, str, AnchorStatus, str]] = []

    def maybe_checkpoint(
        self,
        *,
        tenant_ref: str,
        run_id: str,
        seq: int,
        chain_digest: str,
        now: datetime,
        terminal: bool = False,
    ) -> AnchorReceipt | None:
        key = (tenant_ref, run_id)
        last = self.last_anchored_seq.get(key, 0)
        if not terminal and seq - last < self.cadence_events:
            return None
        try:
            receipt = self._sink.append(
                {
                    "tenantRef": tenant_ref,
                    "runId": run_id,
                    "seq": seq,
                    "chainDigest": chain_digest,
                    "digestFormat": DIGEST_FORMAT,
                    "checkpointAt": rfc3339(now),
                }
            )
            self.last_anchored_seq[key] = seq
            return receipt
        except AgencoveryError as error:
            gap = seq - last
            status = (
                AnchorStatus.ANCHOR_STALE
                if gap >= self.max_unanchored_interval
                else AnchorStatus.ANCHOR_UNVERIFIED
            )
            self.alerts.append((tenant_ref, run_id, status, f"{error.code.value}: gap={gap}"))
            return None

    def check_coverage(self, tenant_ref: str, run_id: str, current_seq: int) -> AnchorStatus:
        last = self.last_anchored_seq.get((tenant_ref, run_id), 0)
        if current_seq - last >= self.max_unanchored_interval:
            return AnchorStatus.ANCHOR_STALE
        return AnchorStatus.ANCHORED


def verify_anchor(
    sink: AnchorSink,
    *,
    tenant_ref: str,
    run_id: str,
    seq: int,
    local_chain_digest: str,
    keys: dict[str, bytes] | None = None,
) -> AnchorVerification:
    # Verify a local prefix digest against an independently retrieved external AnchorReceipt.
    receipt = sink.get_receipt(tenant_ref, run_id, seq)
    if receipt is None:
        return AnchorVerification(
            status=AnchorStatus.ANCHOR_MISSING,
            run_id=run_id,
            seq=seq,
            detail="receipt missing from external sink",
        )
    if keys is not None:
        secret = keys.get(receipt.key_version)
        if secret is None:
            return AnchorVerification(
                status=AnchorStatus.ANCHOR_UNVERIFIED,
                run_id=run_id,
                seq=seq,
                detail=f"unknown key version {receipt.key_version}",
                receipt=receipt,
            )
        body = {
            "tenantRef": receipt.tenant_ref,
            "runId": receipt.run_id,
            "seq": receipt.seq,
            "chainDigest": receipt.chain_digest,
            "digestFormat": receipt.digest_format,
            "checkpointAt": receipt.checkpoint_at,
            "prevReceiptId": receipt.prev_receipt_id,
            "receiptId": receipt.receipt_id,
            "signerId": receipt.signer_id,
            "keyVersion": receipt.key_version,
        }
        expected_sig = _sign(secret, body)
        if not hmac.compare_digest(expected_sig, receipt.signature):
            return AnchorVerification(
                status=AnchorStatus.ANCHOR_MISMATCH,
                run_id=run_id,
                seq=seq,
                detail="receipt signature invalid",
                receipt=receipt,
            )
    if receipt.chain_digest != local_chain_digest:
        return AnchorVerification(
            status=AnchorStatus.ANCHOR_MISMATCH,
            run_id=run_id,
            seq=seq,
            detail="local prefix digest differs from anchored digest",
            receipt=receipt,
        )
    return AnchorVerification(
        status=AnchorStatus.ANCHORED,
        run_id=run_id,
        seq=seq,
        detail="anchored prefix verified",
        receipt=receipt,
    )
