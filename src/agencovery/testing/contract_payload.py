from __future__ import annotations

import hashlib
import hmac

from agencovery.model import sha256_hex
from agencovery.testing.harness import ClaimResult, ContractError, StoreHarness

RUN = "R-TRADE-0042"
TENANT = "T-ACME"
OTHER = "T-BETA"
REV = "rev-a1"
DR7 = b"DR-7: Cash trades settle T+1."
KEY_ACME = b"acme-tenant-key-0001"
KEY_BETA = b"beta-tenant-key-0002"
DAY = 86_400


def ensure(condition: bool) -> None:
    if not condition:
        raise AssertionError("contract check failed")


def code_of(action: object) -> str:
    # Sample: Call a store action that fails with PAYLOAD_PURGED. Return "PAYLOAD_PURGED".
    try:
        action()  # type: ignore[operator]
    except ContractError as error:
        return error.code
    return "NO_ERROR"


def running_with(h: StoreHarness, digest: str, lease_seconds: int = 30) -> ClaimResult:
    # Sample: Create R-TRADE-0042 for T-ACME. W1 claims it. Intent lot-1 names the DR-7 digest.
    h.create_run(RUN, TENANT, REV)
    got = h.claim("W1", [REV], lease_seconds=lease_seconds)
    if got is None:
        raise AssertionError("contract check failed: no claim")
    h.write_intent(
        got.run_id, got.generation, "lot-1", "EXTERNAL_IDEMPOTENT", 0, payload_digest=digest
    )
    return got


class KeyedDigestContract:
    harness: StoreHarness

    def test_same_bytes_two_tenants_give_two_digests(self) -> None:
        # Sample: Key T-ACME and T-BETA. Put DR-7 for both. Get 2 digests that differ.
        h = self.harness
        h.configure_payloads({TENANT: KEY_ACME, OTHER: KEY_BETA}, None)
        first = h.put_payload(TENANT, DR7)
        second = h.put_payload(OTHER, DR7)
        ensure(first != second)
        ensure(h.get_payload(TENANT, first) == DR7)
        ensure(h.get_payload(OTHER, second) == DR7)

    def test_keyed_digest_is_hmac_sha256_of_the_bytes(self) -> None:
        # Sample: Key T-ACME with a key. Put DR-7. Get the HMAC-SHA-256 hex of DR-7 with that key.
        h = self.harness
        h.configure_payloads({TENANT: KEY_ACME}, None)
        digest = h.put_payload(TENANT, DR7)
        ensure(digest == hmac.new(KEY_ACME, DR7, hashlib.sha256).hexdigest())
        ensure(digest != sha256_hex(DR7))

    def test_tenant_without_key_keeps_plain_sha256(self) -> None:
        # Sample: Key T-ACME only. Put DR-7 for T-BETA. Get the plain SHA-256 hex of DR-7.
        h = self.harness
        h.configure_payloads({TENANT: KEY_ACME}, None)
        ensure(h.put_payload(OTHER, DR7) == sha256_hex(DR7))

    def test_keyed_payload_is_not_found_by_plain_digest(self) -> None:
        # Sample: Key T-ACME. Put DR-7. Read the plain SHA-256 of DR-7. Get NOT_FOUND.
        h = self.harness
        h.configure_payloads({TENANT: KEY_ACME}, None)
        h.put_payload(TENANT, DR7)
        ensure(code_of(lambda: h.get_payload(TENANT, sha256_hex(DR7))) == "NOT_FOUND")

    def test_keyed_payload_digest_is_accepted_by_write_intent(self) -> None:
        # Sample: Key T-ACME. Put DR-7. Intent lot-1 names its digest. The chain verifies.
        h = self.harness
        h.configure_payloads({TENANT: KEY_ACME}, None)
        got = running_with(h, h.put_payload(TENANT, DR7))
        ensure(h.verify_chain(got.run_id) is None)

    def test_payload_put_before_the_key_stays_readable(self) -> None:
        # Sample: Put DR-7 for T-ACME with no key. Add the key. Read the old digest. Get DR-7.
        h = self.harness
        old = h.put_payload(TENANT, DR7)
        h.configure_payloads({TENANT: KEY_ACME}, None)
        ensure(h.get_payload(TENANT, old) == DR7)
        ensure(h.put_payload(TENANT, DR7) != old)


class RetentionContract:
    harness: StoreHarness

    def test_sweep_keeps_payload_before_retention_ends(self) -> None:
        # Sample: Retention is 1 day. Put DR-7. Move 23 hours. Sweep. Read DR-7. Get 0 audit rows.
        h = self.harness
        h.configure_payloads(None, DAY)
        digest = h.put_payload(TENANT, DR7)
        h.advance_clock(23 * 3600)
        h.sweep()
        ensure(h.get_payload(TENANT, digest) == DR7)
        ensure(h.purge_audit_count() == 0)

    def test_sweep_purges_payload_after_retention_with_audit(self) -> None:
        # Sample: Retention is 1 day. Put DR-7. Move 25 hours. Sweep. Read DR-7. Get PAYLOAD_PURGED.
        h = self.harness
        h.configure_payloads(None, DAY)
        digest = h.put_payload(TENANT, DR7)
        h.advance_clock(25 * 3600)
        h.sweep()
        ensure(code_of(lambda: h.get_payload(TENANT, digest)) == "PAYLOAD_PURGED")
        ensure(h.purge_audit_count() == 1)

    def test_sweep_twice_writes_one_audit_row(self) -> None:
        # Sample: Retention is 1 day. Put DR-7. Move 25 hours. Sweep twice. Get 1 audit row.
        h = self.harness
        h.configure_payloads(None, DAY)
        h.put_payload(TENANT, DR7)
        h.advance_clock(25 * 3600)
        h.sweep()
        h.sweep()
        ensure(h.purge_audit_count() == 1)

    def test_sweep_keeps_expired_payload_used_by_live_run(self) -> None:
        # Sample: Retention 1 hour. A RUNNING run names DR-7. Move 90 minutes. Sweep. Keep DR-7.
        h = self.harness
        h.configure_payloads(None, 3600)
        digest = h.put_payload(TENANT, DR7)
        running_with(h, digest, lease_seconds=7200)
        h.advance_clock(5400)
        h.sweep()
        ensure(h.get_payload(TENANT, digest) == DR7)
        ensure(h.purge_audit_count() == 0)

    def test_payload_with_no_retention_stays_after_sweep(self) -> None:
        # Sample: No retention time. Put DR-7. Move 400 days. Sweep. Read DR-7. Get DR-7.
        h = self.harness
        digest = h.put_payload(TENANT, DR7)
        h.advance_clock(400 * DAY)
        h.sweep()
        ensure(h.get_payload(TENANT, digest) == DR7)

    def test_put_after_retention_purge_stores_bytes_again(self) -> None:
        # Sample: Retention 1 day. Purge DR-7 by sweep. Put DR-7 again. Read it. Get DR-7.
        h = self.harness
        h.configure_payloads(None, DAY)
        digest = h.put_payload(TENANT, DR7)
        h.advance_clock(25 * 3600)
        h.sweep()
        ensure(h.put_payload(TENANT, DR7) == digest)
        ensure(h.get_payload(TENANT, digest) == DR7)
        h.sweep()
        ensure(h.get_payload(TENANT, digest) == DR7)
