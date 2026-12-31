import json
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from examples.batch_jobs.scenario import LEASE_SECONDS, start_and_kill, statuses

from agencovery.dashboard import make_server
from agencovery.dashboard.server import DashboardServer
from agencovery.model import AgencoveryError, ErrorCode
from agencovery.store.sqlite import SqliteStore


def template(root: Path) -> str:
    # Sample: Root R. Get a worker command line with the placeholders {worker} and {revision}.
    return (
        f'"{sys.executable}" -m examples.batch_jobs.worker --root "{root}" --worker {{worker}} '
        f"--revision {{revision}} --lease {LEASE_SECONDS} --pause 0.1"
    )


@pytest.fixture()
def served(tmp_path: Path) -> Iterator[tuple[DashboardServer, Path]]:
    # Sample: Make 10 runs with 5 crashed. Serve them on a free loopback port.
    start_and_kill(tmp_path, lambda _line: None)
    server = make_server(
        "127.0.0.1",
        0,
        lambda: SqliteStore(str(tmp_path / "agc.db")),
        "T-JOBS",
        template(tmp_path),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, tmp_path
    server.shutdown()
    server.stop_workers()
    server.server_close()


def url(server: DashboardServer, path: str) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}{path}"


def post(
    server: DashboardServer, body: dict[str, str], header: bool = True
) -> tuple[int, dict[str, str]]:
    # Sample: POST {"run_id": "R-1"} with the client header. Get the status code and the JSON.
    request = urllib.request.Request(  # noqa: S310
        url(server, "/api/recover"),
        data=json.dumps(body).encode(),
        method="POST",
        headers={"X-Agencovery": "1"} if header else {},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as reply:  # noqa: S310
            return reply.status, json.loads(reply.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


class TestDashboard:
    def test_runs_json(self, served: tuple[DashboardServer, Path]) -> None:
        # Sample: GET /api/runs. Get 10 runs. 5 show CRASHED with percent 20, 30, 50, 80, 90.
        server, _root = served
        with urllib.request.urlopen(url(server, "/api/runs"), timeout=10) as reply:  # noqa: S310
            runs = json.loads(reply.read())["runs"]
        assert len(runs) == 10
        crashed = [r for r in runs if r["health"] == "CRASHED"]
        assert sorted(r["percent"] for r in crashed) == [20, 30, 50, 80, 90]

    def test_recover_endpoint_finishes_only_chosen_run(
        self, served: tuple[DashboardServer, Path]
    ) -> None:
        # Sample: Recover job 6 only. Job 6 ends SUCCEEDED. Jobs 2, 4, 8, 10 stay CRASHED.
        import time

        server, root = served
        chosen = next(s for s in statuses(root) if s.code_revision.endswith("06"))
        code, body = post(server, {"run_id": chosen.run_id})
        assert code == 202, body
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            now = {s.code_revision[-2:]: s.health for s in statuses(root)}
            if now["06"] == "DONE":
                break
            time.sleep(0.5)
        assert now["06"] == "DONE"
        assert [k for k, v in now.items() if v == "CRASHED"] == ["02", "04", "08", "10"]

    def test_recover_live_run_refused(self, served: tuple[DashboardServer, Path]) -> None:
        # Sample: Job 1 is DONE. Recover returns 409 with RUN_NOT_RECOVERABLE.
        server, root = served
        done = next(s for s in statuses(root) if s.health == "DONE")
        code, body = post(server, {"run_id": done.run_id})
        assert code == 409
        assert "RUN_NOT_RECOVERABLE" in body["error"]

    def test_post_without_client_header_refused(self, served: tuple[DashboardServer, Path]) -> None:
        # Sample: A POST with no X-Agencovery header gets 403. No worker starts.
        server, _root = served
        code, _body = post(server, {"run_id": "x"}, header=False)
        assert code == 403
        assert server.started == []

    def test_bind_loopback_only(self, tmp_path: Path) -> None:
        # Sample: Bind 0.0.0.0. Raise BAD_ARGUMENT.
        with pytest.raises(AgencoveryError) as caught:
            make_server("0.0.0.0", 0, lambda: SqliteStore(str(tmp_path / "x.db")), "T-JOBS", "x")  # noqa: S104
        assert caught.value.code == ErrorCode.BAD_ARGUMENT

    def test_wrong_host_header_refused(self, served: tuple[DashboardServer, Path]) -> None:
        # Sample: A request with Host "evil.example" gets 403.
        server, _root = served
        request = urllib.request.Request(  # noqa: S310
            url(server, "/api/runs"), headers={"Host": "evil.example"}
        )
        with pytest.raises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=10)  # noqa: S310
        assert caught.value.code == 403


class TestBadWorkerCommand:
    def test_missing_program_gives_500_with_message(
        self, served: tuple[DashboardServer, Path]
    ) -> None:
        # Sample: The template names a missing program. Recover returns 500 and a message.
        server, root = served
        server.worker_template = "/no/such/program --job {revision}"
        crashed = next(s for s in statuses(root) if s.health == "CRASHED")
        code, body = post(server, {"run_id": crashed.run_id})
        assert code == 500
        assert "cannot start worker" in body["error"]


class TestRecoverAll:
    def test_recover_all_finishes_every_crashed_run_within_cap(
        self, served: tuple[DashboardServer, Path]
    ) -> None:
        # Sample: 5 runs CRASHED, cap 2. Recover all queues 5. At most 2 run at once. All end DONE.
        import time

        server, root = served
        server.max_parallel = 2
        request = urllib.request.Request(  # noqa: S310
            url(server, "/api/recover_all"),
            data=b"{}",
            method="POST",
            headers={"X-Agencovery": "1"},
        )
        with urllib.request.urlopen(request, timeout=10) as reply:  # noqa: S310
            assert json.loads(reply.read())["queued"] == 5
        peak = 0
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            peak = max(peak, sum(p.poll() is None for p in server.started))
            if all(s.health == "DONE" for s in statuses(root)):
                break
            time.sleep(0.2)
        assert all(s.health == "DONE" for s in statuses(root))
        assert peak <= 2


def review_server(
    tmp_path: Path, request: dict[str, object] | None = None
) -> tuple[DashboardServer, str]:
    # Sample: Run R-1 holds an unsafe effect with an unknown outcome. The dashboard serves it.
    from agencovery.model import EffectClass, RecoveryPolicy, digest_of, effect_key_for

    store = SqliteStore(str(tmp_path / "agc.db"))
    run_id = store.create_run(
        tenant="T-JOBS",
        request_key="B-1",
        spec_digest=digest_of("S-TRADE-CASH"),
        pins={"model": "deepseek-flash"},
        code_revision="rev-a1",
        max_micro_usd=10**9,
        requester="U-ANA",
        principal="A-BOOKER",
        recovery_policy=RecoveryPolicy.ON,
    )
    claim = store.claim(tenant="T-JOBS", worker="W1", code_revisions=["rev-a1"], lease_seconds=60)
    key = effect_key_for(run_id, 0, "email-1")
    payload = None
    if request is not None:
        payload = store.put_payload(tenant="T-JOBS", data=json.dumps(request).encode())
    store.write_intent(
        run_id,
        claim.run.generation,
        tenant="T-JOBS",
        effect_key=key,
        attempt=1,
        safety_class=EffectClass.EXTERNAL_UNSAFE,
        request_digest=digest_of({"mail": 1}),
        request_payload_digest=payload,
        reserve_micro_usd=0,
    )
    store.mark_review(
        run_id,
        claim.run.generation,
        tenant="T-JOBS",
        effect_key=key,
        code=ErrorCode.EFFECT_OUTCOME_UNKNOWN,
    )
    store.close()
    server = make_server(
        "127.0.0.1", 0, lambda: SqliteStore(str(tmp_path / "agc.db")), "T-JOBS", "x"
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, run_id


class TestResolve:
    def test_resolve_stop_ends_the_run_and_bad_decision_is_refused(self, tmp_path: Path) -> None:
        # Sample: Run R-1 needs review. FOO gives 409. STOP gives 200 and state FAILED.
        server, run_id = review_server(tmp_path)
        try:

            def send(decision: str) -> tuple[int, dict[str, str]]:
                request = urllib.request.Request(  # noqa: S310
                    url(server, "/api/resolve"),
                    data=json.dumps({"run_id": run_id, "decision": decision}).encode(),
                    method="POST",
                    headers={"X-Agencovery": "1"},
                )
                try:
                    with urllib.request.urlopen(request, timeout=10) as reply:  # noqa: S310
                        return reply.status, json.loads(reply.read())
                except urllib.error.HTTPError as error:
                    return error.code, json.loads(error.read())

            assert send("FOO")[0] == 409
            assert send("STOP")[0] == 200
            store = SqliteStore(str(tmp_path / "agc.db"))
            assert store.get_run(run_id, tenant="T-JOBS").state.value == "FAILED"
            store.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_happened_without_rows_is_refused_for_a_group(self, tmp_path: Path) -> None:
        # Sample: A group of 1 row waits. HAPPENED with only a digest gives 409. The run waits.
        group = {"operation": "send_group", "request": {"rows": [{"key": "T-1"}]}}
        server, run_id = review_server(tmp_path, group)
        try:
            request = urllib.request.Request(  # noqa: S310
                url(server, "/api/resolve"),
                data=json.dumps(
                    {"run_id": run_id, "decision": "HAPPENED", "result_digest": "a" * 64}
                ).encode(),
                method="POST",
                headers={"X-Agencovery": "1"},
            )
            with pytest.raises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request, timeout=10)  # noqa: S310
            assert caught.value.code == 409
            store = SqliteStore(str(tmp_path / "agc.db"))
            assert store.get_run(run_id, tenant="T-JOBS").state.value == "NEEDS_REVIEW"
            store.close()
        finally:
            server.shutdown()
            server.server_close()
