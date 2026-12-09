import json
from typing import Any

from agencovery.model import AgencoveryError, ErrorCode, EventKind, RecoveryPolicy, digest_of
from agencovery.store.memory import _coerce, _count, _name, _stored, _text_map
from agencovery.store.postgres.base import Base
from agencovery.store.postgres.checkpoint_util import write_checkpoint
from agencovery.store.postgres.conn import Tx
from agencovery.store.postgres.core import (
    append_event,
    build_event,
    commit_event,
    get_run_row,
    save_run,
)
from agencovery.store.postgres.effect_util import need_payload


class ForkOps(Base):
    def fork_run(
        self,
        parent_run_id: str,
        *,
        tenant: str,
        checkpoint_seq: int,
        request_key: str,
        pin_overrides: dict[str, str] | None = None,
        max_micro_usd: int,
        requester: str,
        principal: str,
        recovery_policy: RecoveryPolicy = RecoveryPolicy.ON,
        max_resumes: int = 3,
    ) -> str:
        # Sample: Fork R-TRADE-0042 at checkpoint 3. Get a new PENDING run with events 1 and 2.
        # Sample: Fork with model scripted-2. Get a PIN_CHANGED event 3 with old and new pins.
        # Sample: Fork twice with the same request key. Get the same run ID. No new events.
        policy = _coerce(RecoveryPolicy, recovery_policy, "recovery_policy")
        _count(checkpoint_seq, "checkpoint_seq", 1)
        _count(max_micro_usd, "max_micro_usd")
        _count(max_resumes, "max_resumes")
        overrides = _text_map({} if pin_overrides is None else pin_overrides, "pin_overrides")
        for text, name in (
            (parent_run_id, "parent_run_id"),
            (tenant, "tenant"),
            (request_key, "request_key"),
            (requester, "requester"),
            (principal, "principal"),
        ):
            _name(text, name)

        def work(tx: Tx) -> str:
            parent = get_run_row(tx, parent_run_id, tenant, lock=False)
            cut = tx.one(
                "SELECT * FROM agc_checkpoints WHERE run_id = %s AND seq = %s",
                (parent_run_id, checkpoint_seq),
            )
            if cut is None:
                raise AgencoveryError(ErrorCode.NOT_FOUND, f"checkpoint {checkpoint_seq}")
            old_pins = dict(parent["pins"])
            pins = {**old_pins, **overrides}
            changed = {k: v for k, v in pins.items() if old_pins.get(k) != v}
            change = _stored({"old": {k: old_pins.get(k) for k in changed}, "new": changed})
            lineage = {"parent_run_id": parent_run_id, "fork_seq": checkpoint_seq}
            old = tx.one(
                "SELECT * FROM agc_runs WHERE tenant = %s AND request_key = %s",
                (tenant, request_key),
            )
            if old is not None:
                first = tx.one(
                    "SELECT body_text FROM agc_events WHERE run_id = %s AND seq = 1",
                    (old["run_id"],),
                )
                body = json.loads(first["body_text"]) if first else {}
                same = (
                    body.get("parent_run_id") == parent_run_id
                    and body.get("fork_seq") == checkpoint_seq
                    and dict(old["pins"]) == pins
                    and old["max_micro_usd"] == max_micro_usd
                    and old["requester"] == requester
                    and old["principal"] == principal
                    and old["recovery_policy"] == policy.value
                    and old["max_resumes"] == max_resumes
                )
                if not same:
                    raise AgencoveryError(ErrorCode.ALREADY_RECORDED, request_key)
                return str(old["run_id"])
            need_payload(tx, tenant, cut["state_payload_digest"])
            run_id = "R-" + digest_of([tenant, request_key])[:16]
            body_in: dict[str, Any] = {
                "tenant": tenant,
                "request_key": request_key,
                "spec_digest": parent["spec_digest"],
                "pins": old_pins,
                "code_revision": parent["code_revision"],
                "max_micro_usd": max_micro_usd,
                "max_resumes": max_resumes,
                "recovery_policy": policy.value,
                "requester": requester,
                "principal": principal,
                **lineage,
            }
            run = tx.one(
                "INSERT INTO agc_runs (run_id, tenant, request_key, spec_digest, state, "
                "code_revision, pins, recovery_policy, max_resumes, max_micro_usd, requester, "
                "principal, created_at) VALUES (%s, %s, %s, %s, 'PENDING', %s, %s::jsonb, %s, "
                "%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING *",
                (
                    run_id,
                    tenant,
                    request_key,
                    parent["spec_digest"],
                    parent["code_revision"],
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
                raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "run ID in use")
            commit_event(tx, run, build_event(tx, run, EventKind.RUN_CREATED, _stored(body_in)))
            save_run(tx, run)
            write_checkpoint(
                tx,
                run,
                tenant,
                state_digest=cut["state_digest"],
                state_payload_digest=cut["state_payload_digest"],
                blob_digest=cut["blob_digest"],
                workspace_digest=cut["workspace_digest"],
                pins_digest=cut["pins_digest"],
            )
            if changed:
                append_event(tx, run, EventKind.PIN_CHANGED, change)
            return run_id

        return self._run(work)
