from agencovery.model import AgencoveryError, CacheEntry, ErrorCode, payload_address
from agencovery.store.memory_cache import _digest, _name, _seq
from agencovery.store.postgres.base import Base
from agencovery.store.postgres.conn import Tx
from agencovery.store.postgres.core import get_run_row


class CacheOps(Base):
    _payload_keys: dict[str, bytes]

    def cache_put(
        self,
        *,
        tenant: str,
        namespace: str,
        request_bytes: bytes,
        response_bytes: bytes,
        source_run_id: str,
        source_seq: int,
    ) -> str:
        # Sample: Put prompt P-1 and answer A-1 for T-ACME in "replay". Get the key digest of P-1.
        # Sample: Put P-1 again with answer A-2. Keep A-1. Get the same key digest.
        _name(tenant, "tenant")
        _name(namespace, "namespace")
        _name(source_run_id, "source_run_id")
        _seq(source_seq)
        if not isinstance(request_bytes, bytes) or not isinstance(response_bytes, bytes):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "bytes")
        key = self._payload_keys.get(tenant)
        key_digest = payload_address(request_bytes, key)

        def work(tx: Tx) -> str:
            get_run_row(tx, source_run_id, tenant, lock=False)
            row = tx.one(
                "SELECT request, revoked_by FROM agc_cache_entries "
                "WHERE tenant = %s AND namespace = %s AND key_digest = %s FOR UPDATE",
                (tenant, namespace, key_digest),
            )
            if row is not None and row["revoked_by"] is None:
                if bytes(row["request"]) != request_bytes:
                    raise AgencoveryError(ErrorCode.CACHE_KEY_COLLISION, key_digest)
                return key_digest
            tx.run(
                "INSERT INTO agc_cache_entries (tenant, namespace, key_digest, request, response, "
                "source_run_id, source_seq, entry_digest) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (tenant, namespace, key_digest) DO UPDATE SET "
                "request = EXCLUDED.request, response = EXCLUDED.response, "
                "source_run_id = EXCLUDED.source_run_id, source_seq = EXCLUDED.source_seq, "
                "entry_digest = EXCLUDED.entry_digest, revoked_by = NULL, "
                "revoked_reason = NULL, revoked_at = NULL "
                "WHERE agc_cache_entries.revoked_by IS NOT NULL",
                (
                    tenant,
                    namespace,
                    key_digest,
                    request_bytes,
                    response_bytes,
                    source_run_id,
                    source_seq,
                    payload_address(response_bytes, key),
                ),
            )
            return key_digest

        return self._run(work)

    def cache_get(self, *, tenant: str, namespace: str, key_digest: str) -> CacheEntry | None:
        # Sample: Get P-1 of T-ACME in "replay". Get the entry. Get P-1 in "tests". Get none.
        # Sample: Get a revoked entry. Get none.
        _name(tenant, "tenant")
        _name(namespace, "namespace")
        _digest(key_digest, "key_digest")

        def work(tx: Tx) -> CacheEntry | None:
            row = tx.one(
                "SELECT * FROM agc_cache_entries WHERE tenant = %s AND namespace = %s "
                "AND key_digest = %s AND revoked_by IS NULL",
                (tenant, namespace, key_digest),
            )
            if row is None:
                return None
            return CacheEntry(
                tenant,
                namespace,
                key_digest,
                bytes(row["request"]),
                bytes(row["response"]),
                row["source_run_id"],
                int(row["source_seq"]),
                row["entry_digest"],
            )

        return self._run(work)

    def cache_revoke(
        self, *, tenant: str, namespace: str, key_digest: str, actor: str, reason: str
    ) -> bool:
        # Sample: U-OPS revokes P-1 with reason "bad answer". Get true. Revoke again. Get false.
        _name(tenant, "tenant")
        _name(namespace, "namespace")
        _digest(key_digest, "key_digest")
        _name(actor, "actor")
        _name(reason, "reason")

        def work(tx: Tx) -> bool:
            row = tx.one(
                "UPDATE agc_cache_entries SET revoked_by = %s, revoked_reason = %s, "
                "revoked_at = %s WHERE tenant = %s AND namespace = %s AND key_digest = %s "
                "AND revoked_by IS NULL RETURNING key_digest",
                (actor, reason, tx.now(), tenant, namespace, key_digest),
            )
            return row is not None

        return self._run(work)
