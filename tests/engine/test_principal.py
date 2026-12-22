import json
import threading
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agencovery.cli import commands
from agencovery.dashboard import make_server
from agencovery.engine import check
from agencovery.engine.check import CheckLimits
from agencovery.engine.report import build_report
from agencovery.engine.status import describe_run
from agencovery.model import digest_of
from agencovery.store.sqlite import SqliteStore

TENANT = "T-ACME"


def seed(path: Path) -> SqliteStore:
    # Sample: 3 runs of A-BOOKER (1 crashed) and 2 runs of A-PX (none crashed).
    store = SqliteStore(str(path))
    for agent, count in (("A-BOOKER", 3), ("A-PX", 2)):
        for n in range(count):
            store.create_run(
                tenant=TENANT,
                request_key=f"{agent}-{n}",
                spec_digest=digest_of("S-TRADE-CASH"),
                pins={"model": "m-1"},
                code_revision=f"rev-{agent.lower()}",
                max_micro_usd=10**6,
                requester="U-ANA",
                principal=agent,
            )
    claim = store.claim(
        tenant=TENANT, worker="W1", code_revisions=["rev-a-booker"], lease_seconds=1
    )
    assert claim is not None
    return store


def statuses(store: SqliteStore) -> list:
    later = datetime.now(UTC) + timedelta(seconds=30)
    return [describe_run(store, who, run_id, later) for who, run_id in store.list_run_ids(TENANT)]


class TestPrincipal:
    def test_status_has_the_principal(self, tmp_path: Path) -> None:
        # Sample: Five runs, two agents. The statuses name A-BOOKER 3 times and A-PX 2 times.
        store = seed(tmp_path / "agc.db")
        names = sorted(s.principal for s in statuses(store))
        store.close()
        assert names == ["A-BOOKER"] * 3 + ["A-PX"] * 2

    def test_check_filters_by_principal(self, tmp_path: Path) -> None:
        # Sample: A-BOOKER has 1 crashed run. A-PX has none. Check A-PX gives 0, A-BOOKER gives 2.
        store = seed(tmp_path / "agc.db")
        items = statuses(store)
        store.close()
        px = check.check_runs(check.select_batch(items, None, "A-PX"), CheckLimits())
        booker = check.check_runs(check.select_batch(items, None, "A-BOOKER"), CheckLimits())
        assert px.level == 0
        assert booker.level == 2 and booker.problems == ["CRASHED 1 is over the limit 0"]

    def test_report_has_a_principal_column(self, tmp_path: Path) -> None:
        # Sample: Report for A-PX. It has 2 lines. Each line names A-PX.
        store = seed(tmp_path / "agc.db")
        items = statuses(store)
        body = build_report(store, items, None, "2026-12-12T10:00:00+00:00", "A-PX")
        store.close()
        assert body["runs"] == 2 and body["agent"] == "A-PX"
        assert {line["principal"] for line in body["lines"]} == {"A-PX"}

    def test_status_command_filters_by_agent(self, tmp_path: Path) -> None:
        # Sample: Status with principal A-PX prints 2 lines. Each line ends with agent=A-PX.
        store = seed(tmp_path / "agc.db")
        lines: list[str] = []
        commands.run_status(store, TENANT, lines.append, "A-PX")
        store.close()
        assert len(lines) == 2 and all(line.endswith("agent=A-PX") for line in lines)


class TestDashboardAgent:
    def test_runs_json_has_principal_and_filter(self, tmp_path: Path) -> None:
        # Sample: /api/runs has 5 runs. /api/runs?agent=A-PX has 2 runs.
        seed(tmp_path / "agc.db").close()
        server = make_server(
            "127.0.0.1", 0, lambda: SqliteStore(str(tmp_path / "agc.db")), TENANT, "x"
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}/api/runs"
            with urllib.request.urlopen(base, timeout=10) as reply:
                everything = json.loads(reply.read())["runs"]
            with urllib.request.urlopen(base + "?agent=A-PX", timeout=10) as reply:  # noqa: S310
                only = json.loads(reply.read())["runs"]
        finally:
            server.shutdown()
            server.server_close()
        assert len(everything) == 5 and {r["principal"] for r in everything} == {"A-BOOKER", "A-PX"}
        assert len(only) == 2 and {r["principal"] for r in only} == {"A-PX"}
