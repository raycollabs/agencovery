import inspect
from pathlib import Path
from typing import Any

import pytest

from agencovery.mcp import READ_TOOL_NAMES, ReadTools
from agencovery.mcp.server import build_server
from agencovery.model import (
    AgencoveryError,
    EffectClass,
    ErrorCode,
    Outcome,
    digest_of,
    effect_key_for,
)
from agencovery.redact import RuleRedactor
from agencovery.store.sqlite import SqliteStore

REV = "rev-a1"
LEAK = "sk-" + "abcdefghij" * 3


def make_run(store: SqliteStore, tenant: str, key: str) -> str:
    # Sample: Make run B-77 for T-ACME. Book lot-1 with a note that holds an API key.
    run_id = store.create_run(
        tenant=tenant,
        request_key=key,
        spec_digest=digest_of("S-TRADE-CASH"),
        pins={"model": "m-1"},
        code_revision=REV,
        max_micro_usd=100_000,
        requester="U-ANA",
        principal="agent-trade",
    )
    claim = store.claim(tenant=tenant, worker="W1", code_revisions=[REV])
    assert claim is not None
    gen = claim.run.generation
    effect_key = effect_key_for(run_id, 0, "lot-1")
    store.write_intent(
        run_id,
        gen,
        tenant=tenant,
        effect_key=effect_key,
        attempt=1,
        safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
        request_digest=digest_of({"lot": 1}),
        request_payload_digest=None,
        reserve_micro_usd=0,
    )
    store.write_receipt(
        run_id,
        gen,
        tenant=tenant,
        effect_key=effect_key,
        attempt=1,
        outcome=Outcome.OK,
        error_class=None,
        result_digest=digest_of({"ok": True}),
        result_payload_digest=None,
        charge_micro_usd=0,
    )
    store.append_note(
        run_id, gen, tenant=tenant, app_kind="memo", body={"api_key": LEAK, "text": "lot 1"}
    )
    return run_id


@pytest.fixture
def setup(tmp_path: Path) -> tuple[ReadTools, str, str]:
    store = SqliteStore(str(tmp_path / "agc.db"))
    acme = make_run(store, "T-ACME", "B-77")
    beta = make_run(store, "T-BETA", "B-81")
    return ReadTools(store, RuleRedactor()), acme, beta


class TestReadTools:
    def test_read_tool_returns_redacted_events(self, setup: tuple[ReadTools, str, str]) -> None:
        # Sample: A note holds api_key sk-abc.... Read events of B-77. The text has no key value.
        tools, acme, _ = setup
        page = tools.read_events(tenant="T-ACME", run_id=acme)
        assert LEAK not in str(page)
        assert "[REDACTED]" in str(page)
        assert "lot 1" in str(page)

    def test_events_are_paged(self, setup: tuple[ReadTools, str, str]) -> None:
        # Sample: The run has 5 events. Limit 2 gives seq 1 and 2. The next page starts at 2.
        tools, acme, _ = setup
        first = tools.read_events(tenant="T-ACME", run_id=acme, limit=2)
        assert [e["seq"] for e in first["events"]] == [1, 2]
        assert first["next_after_seq"] == 2
        seen = [e["seq"] for e in first["events"]]
        after = first["next_after_seq"]
        while after is not None:
            nxt = tools.read_events(tenant="T-ACME", run_id=acme, after_seq=after, limit=2)
            seen += [e["seq"] for e in nxt["events"]]
            after = nxt["next_after_seq"]
        assert seen == list(range(1, len(seen) + 1)) and len(seen) >= 5
        with pytest.raises(AgencoveryError) as caught:
            tools.read_events(tenant="T-ACME", run_id=acme, limit=0)
        assert caught.value.code == ErrorCode.BAD_ARGUMENT

    def test_tenant_isolation(self, setup: tuple[ReadTools, str, str]) -> None:
        # Sample: T-ACME asks for the run of T-BETA. Get RUN_NOT_FOUND. The list holds one run.
        tools, acme, beta = setup
        assert tools.list_runs(tenant="T-ACME") == {"runs": [acme]}
        for call in (tools.get_run, tools.read_events, tools.get_effects, tools.verify_chain):
            with pytest.raises(AgencoveryError) as caught:
                call(tenant="T-ACME", run_id=beta)
            assert caught.value.code == ErrorCode.RUN_NOT_FOUND
        with pytest.raises(AgencoveryError) as empty:
            tools.list_runs(tenant="")
        assert empty.value.code == ErrorCode.BAD_ARGUMENT

    def test_read_results_are_plain_and_complete(self, setup: tuple[ReadTools, str, str]) -> None:
        # Sample: Get run B-77 and its effects. State is "RUNNING". Lot 1 has outcome "OK".
        tools, acme, _ = setup
        assert tools.get_run(tenant="T-ACME", run_id=acme)["state"] == "RUNNING"
        effects = tools.get_effects(tenant="T-ACME", run_id=acme)["effects"]
        assert effects[0]["outcome"] == "OK"
        assert tools.verify_chain(tenant="T-ACME", run_id=acme) == {"ok": True}

    def test_no_write_path(self) -> None:
        # Sample: List the tools. Only 5 read names exist. No name starts with a write verb.
        names = {n for n, f in inspect.getmembers(ReadTools, inspect.isfunction) if n[0] != "_"}
        assert names == set(READ_TOOL_NAMES)
        source = inspect.getsource(ReadTools)
        for verb in ("write_", "append_", "claim", "end(", "request_cancel", "resolve_"):
            assert verb not in source

    def test_missing_sdk_gives_typed_error(
        self, setup: tuple[ReadTools, str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Sample: The module mcp.server.fastmcp is absent. Build the server. Get UNKNOWN_ADAPTER.
        import importlib

        real: Any = importlib.import_module

        def fake(name: str, *a: Any) -> Any:
            if name.startswith("mcp"):
                raise ImportError(name)
            return real(name, *a)

        monkeypatch.setattr(importlib, "import_module", fake)
        with pytest.raises(AgencoveryError) as caught:
            build_server(setup[0])
        assert caught.value.code == ErrorCode.UNKNOWN_ADAPTER
        assert "agencovery[mcp]" in caught.value.detail
