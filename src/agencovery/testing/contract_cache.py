from __future__ import annotations

import hashlib
import json

from agencovery.model import digest_of
from agencovery.testing.contract_payload import (
    KEY_ACME,
    KEY_BETA,
    OTHER,
    RUN,
    TENANT,
    code_of,
    ensure,
)
from agencovery.testing.harness import StoreHarness

REQUEST = json.dumps({"model": "scripted-1", "prompt": "Book 100 shares of B-77"}).encode()
ANSWER = json.dumps({"text": "Booked lot-1"}).encode()
OTHER_ANSWER = json.dumps({"text": "Booked lot-9"}).encode()
SPACE = "replay"


def ready(h: StoreHarness) -> None:
    # Sample: Create R-TRADE-0042 for T-ACME. Claim it as W1. The run can be a cache source.
    h.create_run(RUN, TENANT, "rev-a1")
    h.claim("W1", ["rev-a1"])


class CacheContract:
    harness: StoreHarness

    def test_put_then_get_returns_the_entry(self) -> None:
        # Sample: Put prompt P-1 and answer A-1 from R-TRADE-0042 seq 7. Get both byte strings back.
        h = self.harness
        ready(h)
        key = h.cache_put(TENANT, SPACE, REQUEST, ANSWER, RUN, 7)
        entry = h.cache_get(TENANT, SPACE, key)
        if entry is None:
            raise AssertionError("entry")
        ensure(entry["request_bytes"] == REQUEST and entry["response_bytes"] == ANSWER)
        ensure(entry["source_seq"] == 7 and entry["key_digest"] == key)

    def test_unkeyed_tenant_gets_the_plain_digest(self) -> None:
        # Sample: T-ACME has no key. Put P-1. The key digest is SHA-256 of the P-1 bytes.
        h = self.harness
        ready(h)
        key = h.cache_put(TENANT, SPACE, REQUEST, ANSWER, RUN, 7)
        ensure(key == hashlib.sha256(REQUEST).hexdigest())

    def test_keyed_tenant_gets_the_store_address(self) -> None:
        # Sample: T-ACME has a key. Put P-1. The key digest equals the put_payload digest of P-1.
        h = self.harness
        h.configure_payloads({TENANT: KEY_ACME}, None)
        ready(h)
        key = h.cache_put(TENANT, SPACE, REQUEST, ANSWER, RUN, 7)
        ensure(key == h.put_payload(TENANT, REQUEST))
        ensure(key != hashlib.sha256(REQUEST).hexdigest())
        ensure(h.cache_get(TENANT, SPACE, hashlib.sha256(REQUEST).hexdigest()) is None)

    def test_two_tenants_with_two_keys_hold_two_entries(self) -> None:
        # Sample: Key T-ACME and T-BETA. Put P-1 for both. Get two key digests. Each reads its own.
        h = self.harness
        h.configure_payloads({TENANT: KEY_ACME, OTHER: KEY_BETA}, None)
        ready(h)
        h.create_run("R-TRADE-0043", OTHER, "rev-a1")
        k1 = h.cache_put(TENANT, SPACE, REQUEST, ANSWER, RUN, 1)
        k2 = h.cache_put(OTHER, SPACE, REQUEST, OTHER_ANSWER, "R-TRADE-0043", 1)
        ensure(k1 != k2)
        ensure(h.cache_get(TENANT, SPACE, k2) is None)
        beta = h.cache_get(OTHER, SPACE, k2)
        ensure(beta is not None and beta["response_bytes"] == OTHER_ANSWER)

    def test_namespace_scopes_the_entry(self) -> None:
        # Sample: Put P-1 in "replay". Get P-1 in "tests". Get none.
        h = self.harness
        ready(h)
        key = h.cache_put(TENANT, SPACE, REQUEST, ANSWER, RUN, 7)
        ensure(h.cache_get(TENANT, "tests", key) is None)

    def test_second_put_keeps_the_first_entry(self) -> None:
        # Sample: Put P-1 with A-1. Put P-1 with A-2. Get the same key. Read A-1.
        h = self.harness
        ready(h)
        first = h.cache_put(TENANT, SPACE, REQUEST, ANSWER, RUN, 7)
        again = h.cache_put(TENANT, SPACE, REQUEST, OTHER_ANSWER, RUN, 9)
        entry = h.cache_get(TENANT, SPACE, first)
        ensure(first == again and entry is not None and entry["response_bytes"] == ANSWER)

    def test_revoked_entry_is_a_miss_and_can_be_put_again(self) -> None:
        # Sample: U-OPS revokes P-1. Get none. Revoke again. Get false. Put P-1 with A-2. Read A-2.
        h = self.harness
        ready(h)
        key = h.cache_put(TENANT, SPACE, REQUEST, ANSWER, RUN, 7)
        ensure(h.cache_revoke(TENANT, SPACE, key, "U-OPS", "bad answer") is True)
        ensure(h.cache_get(TENANT, SPACE, key) is None)
        ensure(h.cache_revoke(TENANT, SPACE, key, "U-OPS", "bad answer") is False)
        h.cache_put(TENANT, SPACE, REQUEST, OTHER_ANSWER, RUN, 9)
        entry = h.cache_get(TENANT, SPACE, key)
        ensure(entry is not None and entry["response_bytes"] == OTHER_ANSWER)

    def test_unknown_source_run_is_refused(self) -> None:
        # Sample: Put P-1 from run R-NONE. Raise RUN_NOT_FOUND. Get none.
        h = self.harness
        ready(h)
        ensure(
            code_of(lambda: h.cache_put(TENANT, SPACE, REQUEST, ANSWER, "R-NONE", 1))
            == "RUN_NOT_FOUND"
        )
        ensure(h.cache_get(TENANT, SPACE, hashlib.sha256(REQUEST).hexdigest()) is None)

    def test_bad_arguments_are_refused(self) -> None:
        # Sample: Use namespace "". Raise BAD_ARGUMENT. Use key "abc". Raise BAD_DIGEST.
        h = self.harness
        ready(h)
        ensure(code_of(lambda: h.cache_put(TENANT, "", REQUEST, ANSWER, RUN, 1)) == "BAD_ARGUMENT")
        ensure(code_of(lambda: h.cache_get(TENANT, SPACE, "abc")) == "BAD_DIGEST")
        ensure(
            code_of(lambda: h.cache_revoke(TENANT, SPACE, digest_of(1), "", "x")) == "BAD_ARGUMENT"
        )

    def test_cache_hit_event_extends_the_chain(self) -> None:
        # Sample: Append CACHE_HIT with source R-TRADE-0042 seq 7. The chain verifies. Kind is last.
        h = self.harness
        ready(h)
        key = h.cache_put(TENANT, SPACE, REQUEST, ANSWER, RUN, 7)
        h.append_engine_event(
            RUN,
            1,
            "CACHE_HIT",
            {"namespace": SPACE, "key_digest": key, "source_run_id": RUN, "source_seq": 7},
        )
        ensure(h.event_kinds(RUN)[-1] == "CACHE_HIT")
        ensure(h.verify_chain(RUN) is None)
