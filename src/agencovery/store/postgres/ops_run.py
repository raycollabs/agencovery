import json
from datetime import timedelta
from typing import Any

from agencovery.model import (
    ACTIVE_STATES,
    AgencoveryError,
    Claim,
    ErrorCode,
    EventKind,
    RecoveryPolicy,
    RunState,
    RunView,
    check_transition,
    digest_of,
    require_tenant,
)
from agencovery.model.digest import rfc3339
from agencovery.store.memory import (
    _coerce,
    _count,
    _digest,
    _lease,
    _name,
    _stored,
    _text_map,
)
from agencovery.store.postgres.base import Base
from agencovery.store.postgres.conn import Tx
from agencovery.store.postgres.core import (
    build_event,
    commit_event,
    fence,
    get_run_row,
    save_run,
    set_state,
)
from agencovery.store.postgres.lifecycle import current_view, end_expired

IDENTITY_FIELDS = (
    "spec_digest",
    "pins",
    "code_revision",
    "max_micro_usd",
    "requester",
    "principal",
    "recovery_policy",
    "max_resumes",
)


class RunOps(Base):
    def health(self) -> None:
        self._run(lambda tx: tx.one("SELECT 1 AS ok"))

    def create_run(
        self,
        *,
        tenant: str,
        request_key: str,
        spec_digest: str,
        pins: dict[str, str],
        code_revision: str,
        max_micro_usd: int,
        requester: str,
        principal: str,
        recovery_policy: RecoveryPolicy = RecoveryPolicy.ON,
        max_resumes: int = 3,
    ) -> str:
        # Sample: Create run for T-ACME and "trade-0042" twice. Get the same run ID both times.
        _digest(spec_digest, "spec_digest")
        policy = _coerce(RecoveryPolicy, recovery_policy, "recovery_policy")
        _count(max_micro_usd, "max_micro_usd")
        _count(max_resumes, "max_resumes")
        pins = _text_map(pins, "pins")
        for text, name in (
            (tenant, "tenant"),
            (request_key, "request_key"),
            (code_revision, "code_revision"),
            (requester, "requester"),
            (principal, "principal"),
        ):
            _name(text, name)
        sent: dict[str, Any] = {
            "spec_digest": spec_digest,
            "pins": pins,
            "code_revision": code_revision,
            "max_micro_usd": max_micro_usd,
            "requester": requester,
            "principal": principal,
            "recovery_policy": policy.value,
            "max_resumes": max_resumes,
        }
        body = _stored({"tenant": tenant, "request_key": request_key, **sent})

        def known(tx: Tx) -> str | None:
            old = tx.one(
                "SELECT * FROM agc_runs WHERE tenant = %s AND request_key = %s",
                (tenant, request_key),
            )
            if old is None:
                return None
            if any(old[name] != sent[name] for name in IDENTITY_FIELDS):
                raise AgencoveryError(ErrorCode.ALREADY_RECORDED, request_key)
            return str(old["run_id"])

        def work(tx: Tx) -> str:
            found = known(tx)
            if found is not None:
                return found
            run_id = "R-" + digest_of([tenant, request_key])[:16]
            run = tx.one(
                "INSERT INTO agc_runs (run_id, tenant, request_key, spec_digest, state, "
                "code_revision, pins, recovery_policy, max_resumes, max_micro_usd, requester, "
                "principal, created_at) VALUES (%s, %s, %s, %s, 'PENDING', %s, %s::jsonb, %s, "
                "%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING *",
                (
                    run_id,
                    tenant,
                    request_key,
                    spec_digest,
                    code_revision,
                    json.dumps(pins),
                    policy.value,
                    max_resumes,
                    max_micro_usd,
                    requester,
                    principal,
                    tx.now(),
                ),
            )
            if run is None:
                found = known(tx)
                if found is None:
                    raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "run ID in use")
                return found
            commit_event(tx, run, build_event(tx, run, EventKind.RUN_CREATED, body))
            save_run(tx, run)
            return run_id

        return self._run(work)

    def get_run(self, run_id: str, *, tenant: str) -> RunView:
        def work(tx: Tx) -> RunView:
            run = get_run_row(tx, run_id, tenant, lock=False)
            if run["totals_dirty"]:
                run = get_run_row(tx, run_id, tenant)
            return current_view(tx, run)

        return self._run(work)

    def claim(
        self, *, tenant: str, worker: str, code_revisions: list[str], lease_seconds: int = 30
    ) -> Claim | None:
        # Sample: Claim R-TRADE-0042 for T-ACME as W1. Never select or mutate a T-BETA run.
        scoped_tenant = require_tenant(tenant)
        _name(scoped_tenant, "tenant")
        _lease(lease_seconds)
        _name(worker, "worker")
        if not isinstance(code_revisions, list | tuple) or not code_revisions:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "code_revisions")
        for revision in code_revisions:
            _name(revision, "code_revisions")
        _stored({"generation": 1, "worker": worker, "previous": RunState.PENDING.value})
        revisions = list(code_revisions)

        def work(tx: Tx) -> Claim | None:
            now = tx.now()
            while True:
                run = tx.one(
                    "SELECT * FROM agc_runs WHERE tenant = %s AND code_revision = ANY(%s) "
                    "AND (state = 'PENDING' "
                    "OR (state IN ('RUNNING', 'RECOVERING') AND lease_until < %s "
                    "AND recovery_policy = 'ON')) ORDER BY created_at, run_id LIMIT 1 "
                    "FOR UPDATE SKIP LOCKED",
                    (scoped_tenant, revisions, now),
                )
                if run is None:
                    return None
                if run["tenant"] != scoped_tenant:
                    raise AgencoveryError(ErrorCode.TENANT_MISMATCH, str(run["run_id"]))
                previous = run["owner"]
                old_state = RunState(run["state"])
                expired = old_state in ACTIVE_STATES
                if expired:
                    if end_expired(tx, run):
                        save_run(tx, run)
                        continue
                    run["resume_count"] += 1
                had = tx.one(
                    "SELECT 1 AS found FROM agc_events WHERE run_id = %s AND kind = 'CLAIMED' "
                    "LIMIT 1",
                    (run["run_id"],),
                )
                fresh = had is None and run["last_checkpoint_seq"] == 0
                new_state = RunState.RUNNING if fresh and not expired else RunState.RECOVERING
                check_transition(old_state, new_state)
                body = {"generation": run["generation"] + 1, "worker": worker}
                body["previous"] = old_state.value
                event = build_event(
                    tx, run, EventKind.CLAIMED, body, generation=run["generation"] + 1
                )
                run["generation"] += 1
                run["owner"] = worker
                run["wait_code"] = None
                run["lease_until"] = now + timedelta(seconds=lease_seconds)
                run["state"] = new_state.value
                commit_event(tx, run, event)
                save_run(tx, run)
                return Claim(current_view(tx, run), expired, previous)

        return self._run(work)

    def check_dispatch(self, run_id: str, generation: int, *, tenant: str) -> None:
        def work(tx: Tx) -> None:
            run = fence(tx, run_id, generation, tenant)
            if run["cancel_requested"]:
                raise AgencoveryError(ErrorCode.DISPATCH_CANCELLED, run_id)

        self._run(work)

    def heartbeat(
        self, run_id: str, generation: int, *, tenant: str, lease_seconds: int = 30
    ) -> str:
        # Sample: Heartbeat as generation 1 at 10:00:10 with 30 s. Get lease end 10:00:40.
        _lease(lease_seconds)

        def work(tx: Tx) -> str:
            run = fence(tx, run_id, generation, tenant)
            run["lease_until"] = tx.now() + timedelta(seconds=lease_seconds)
            save_run(tx, run)
            return rfc3339(run["lease_until"])

        return self._run(work)

    def sweep(self, *, tenant: str | None = None, global_maintenance: bool = False) -> list[str]:
        # Sample: Sweep a RUNNING run with expired lease, recovery on. Get its ID. State PENDING.
        if tenant is None and not global_maintenance:
            raise AgencoveryError(
                ErrorCode.TENANT_SCOPE_REQUIRED,
                "sweep requires tenant or explicit global_maintenance=True",
            )
        scoped_tenant = require_tenant(tenant) if tenant is not None else None
        done: list[str] = []

        def work(tx: Tx) -> str | None:
            if scoped_tenant is not None:
                run = tx.one(
                    "SELECT * FROM agc_runs WHERE tenant = %s "
                    "AND state IN ('RUNNING', 'RECOVERING') AND lease_until < %s "
                    "ORDER BY created_at, run_id LIMIT 1 FOR UPDATE SKIP LOCKED",
                    (scoped_tenant, tx.now()),
                )
            else:
                run = tx.one(
                    "SELECT * FROM agc_runs WHERE state IN ('RUNNING', 'RECOVERING') "
                    "AND lease_until < %s ORDER BY created_at, run_id LIMIT 1 "
                    "FOR UPDATE SKIP LOCKED",
                    (tx.now(),),
                )
            if run is None:
                return None
            if not end_expired(tx, run):
                run["resume_count"] += 1
                set_state(run, RunState.PENDING)
                run["wait_code"] = ErrorCode.LEASE_EXPIRED.value
                save_run(tx, run)
            return str(run["run_id"])

        while (found := self._run(work)) is not None:
            done.append(found)
        if scoped_tenant is None:
            self._expire_payloads()
        return done
