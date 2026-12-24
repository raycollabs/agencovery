from __future__ import annotations

import inspect

import pytest

from agencovery.ports import RunStore
from agencovery.store.memory import MemoryStore

RUN = ["run_id"]
FENCED = ["run_id", "generation"]
EFFECT = ["tenant", "effect_key", "attempt"]

# Sample: heartbeat has positional run_id and generation. Keyword-only tenant and lease_seconds.
EXPECTED: dict[str, tuple[list[str], list[str]]] = {
    "health": ([], []),
    "create_run": (
        [],
        [
            "tenant",
            "request_key",
            "spec_digest",
            "pins",
            "code_revision",
            "max_micro_usd",
            "requester",
            "principal",
            "recovery_policy",
            "max_resumes",
        ],
    ),
    "get_run": (RUN, ["tenant"]),
    "claim": ([], ["tenant", "worker", "code_revisions", "lease_seconds"]),
    "heartbeat": (FENCED, ["tenant", "lease_seconds"]),
    "write_intent": (
        FENCED,
        [*EFFECT, "safety_class", "request_digest", "request_payload_digest", "reserve_micro_usd"],
    ),
    "write_receipt": (
        FENCED,
        [
            *EFFECT,
            "outcome",
            "error_class",
            "result_digest",
            "result_payload_digest",
            "charge_micro_usd",
            "usage",
        ],
    ),
    "write_resolved": (
        FENCED,
        [
            *EFFECT,
            "decision",
            "actor",
            "evidence_digest",
            "result_digest",
            "result_payload_digest",
        ],
    ),
    "append_note": (FENCED, ["tenant", "app_kind", "body"]),
    "append_engine_event": (FENCED, ["tenant", "kind", "body"]),
    "checkpoint": (
        FENCED,
        [
            "tenant",
            "state_digest",
            "state_payload_digest",
            "blob_digest",
            "workspace_digest",
            "pins_digest",
        ],
    ),
    "end": (FENCED, ["tenant", "state", "code"]),
    "read_events": (RUN, ["tenant", "after_seq"]),
    "latest_checkpoint": (RUN, ["tenant"]),
    "read_effects": (RUN, ["tenant"]),
    "verify_chain": (RUN, ["tenant"]),
    "request_cancel": (RUN, ["tenant", "actor"]),
    "mark_review": (FENCED, ["tenant", "effect_key", "code"]),
    "resolve_review": (
        RUN,
        [
            "tenant",
            "effect_key",
            "decision",
            "actor",
            "evidence_digest",
            "result_digest",
            "result_payload_digest",
            "stop_state",
            "review_seq",
        ],
    ),
    "put_payload": ([], ["tenant", "data"]),
    "get_payload": (["digest"], ["tenant"]),
    "purge_payloads": (RUN, ["tenant", "actor", "reason"]),
    "sweep": ([], ["tenant", "global_maintenance"]),
    "open_gate": (FENCED, ["tenant", "gate_id", "proposal_digest", "expires_at"]),
    "decide_gate": (RUN, ["tenant", "gate_id", "proposal_digest", "decision", "actor"]),
    "set_timer": (FENCED, ["tenant", "timer_id", "fire_at"]),
    "fire_due_timers": ([], ["now", "limit"]),
    "expire_due_gates": ([], ["now", "limit"]),
    "cache_put": (
        [],
        ["tenant", "namespace", "request_bytes", "response_bytes", "source_run_id", "source_seq"],
    ),
    "cache_get": ([], ["tenant", "namespace", "key_digest"]),
    "cache_revoke": ([], ["tenant", "namespace", "key_digest", "actor", "reason"]),
    "fork_run": (
        ["parent_run_id"],
        [
            "tenant",
            "checkpoint_seq",
            "request_key",
            "pin_overrides",
            "max_micro_usd",
            "requester",
            "principal",
            "recovery_policy",
            "max_resumes",
        ],
    ),
}

DEFAULTS = {
    "lease_seconds": 30,
    "after_seq": 0,
    "max_resumes": 3,
    "expires_at": None,
    "pin_overrides": None,
    "now": None,
    "limit": 100,
}


def shape(owner: type, name: str) -> tuple[list[str], list[str]]:
    # Sample: Read heartbeat of the port. Get positional [run_id, generation], tenant first.
    parameters = list(inspect.signature(getattr(owner, name)).parameters.values())[1:]
    positional = [
        p.name
        for p in parameters
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    keyword = [p.name for p in parameters if p.kind == inspect.Parameter.KEYWORD_ONLY]
    return positional, keyword


@pytest.mark.parametrize("owner", [RunStore, MemoryStore])
def test_port_signatures_keyword_only(owner: type) -> None:
    # Sample: Read 32 methods of the port and the memory store. Only run_id, generation positional.
    for name, expected in EXPECTED.items():
        assert shape(owner, name) == expected, name
    for name in ("put_payload", "get_payload"):
        assert "tenant" in shape(owner, name)[1]


@pytest.mark.parametrize("owner", [RunStore, MemoryStore])
def test_port_has_all_methods_with_read_effects(owner: type) -> None:
    # Sample: List the public methods of the port. Get 32 names with read_effects.
    public = {n for n in dir(owner) if callable(getattr(owner, n)) and not n.startswith("_")}
    assert set(EXPECTED) <= public
    assert len(EXPECTED) == 32


@pytest.mark.parametrize("owner", [RunStore, MemoryStore])
def test_port_defaults(owner: type) -> None:
    # Sample: Read the defaults. lease_seconds is 30, after_seq is 0, max_resumes is 3.
    found: dict[str, object] = {}
    for name in EXPECTED:
        for p in list(inspect.signature(getattr(owner, name)).parameters.values())[1:]:
            if p.name in DEFAULTS and p.default is not inspect.Parameter.empty:
                found[p.name] = p.default
    assert found == DEFAULTS
