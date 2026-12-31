import ipaddress
import json
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from agencovery.cli.commands import worker_command
from agencovery.dashboard.page import PAGE
from agencovery.engine.status import RunStatus, check_recoverable, describe_run
from agencovery.engine.unknown import check_answer
from agencovery.model import AgencoveryError, Decision, ErrorCode
from agencovery.ports import RunStore

MAX_BODY = 4096
DEFAULT_PARALLEL = 8
CLIENT_HEADER = "X-Agencovery"
DECISIONS = ("NOT_HAPPENED", "HAPPENED", "STOP")


def _plain(item: RunStatus) -> dict[str, Any]:
    # Sample: A status at 50 percent gives a dict with percent 50. No progress gives percent None.
    return {
        "run_id": item.run_id,
        "tenant": item.tenant,
        "principal": item.principal,
        "code_revision": item.code_revision,
        "state": item.state,
        "health": item.health,
        "generation": item.generation,
        "resumes": item.resumes,
        "last_kind": item.last_kind,
        "percent": None if item.progress is None else item.progress.percent,
        "effects_total": item.effects_total,
        "effects_open": item.effects_open,
    }


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        host: str,
        port: int,
        store_factory: Callable[[], RunStore],
        tenant: str,
        worker_template: str,
        max_parallel: int = DEFAULT_PARALLEL,
        operator: str = "O-DASH",
    ) -> None:
        # Sample: Bind 127.0.0.1 port 8765. Bind 0.0.0.0 and raise BAD_ARGUMENT.
        if not ipaddress.ip_address(host).is_loopback:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "dashboard binds to loopback only")
        self.store_factory = store_factory
        self.tenant = tenant
        self.operator = operator
        self.worker_template = worker_template
        self.started: list[subprocess.Popen[bytes]] = []
        self.lock = threading.Lock()
        self.max_parallel = max(1, max_parallel)
        self.queue: deque[str] = deque()
        self.dispatcher: threading.Thread | None = None
        self.stopping = False
        super().__init__((host, port), _Handler)

    def start_one(self, store: RunStore, run_id: str) -> str:
        # Sample: Run J-5 is CRASHED. Start its worker. A live run raises RUN_NOT_RECOVERABLE.
        item = describe_run(store, self.tenant, run_id, datetime.now(UTC))
        check_recoverable(item)
        command = worker_command(self.worker_template, item)
        self.started.append(subprocess.Popen(command))  # noqa: S603
        return command[-1]

    def queue_all(self, store: RunStore) -> int:
        # Sample: 1000 runs, 300 CRASHED. Queue 300. Call again at once. Queue 0 more.
        now = datetime.now(UTC)
        pairs = store.list_run_ids(self.tenant)  # type: ignore[attr-defined]
        with self.lock:
            waiting = set(self.queue)
            found = [
                run_id
                for who, run_id in pairs
                if run_id not in waiting
                and describe_run(store, who, run_id, now).health == "CRASHED"
            ]
            self.queue.extend(found)
            if found and (self.dispatcher is None or not self.dispatcher.is_alive()):
                self.dispatcher = threading.Thread(target=self._dispatch, daemon=True)
                self.dispatcher.start()
        return len(found)

    def _dispatch(self) -> None:
        # Sample: Cap 8. 300 queued. At most 8 workers run at one time. A finished one frees a slot.
        while not self.stopping:
            with self.lock:
                if not self.queue:
                    return
                self.started = [p for p in self.started if p.poll() is None]
                room = len(self.started) < self.max_parallel
                run_id = self.queue.popleft() if room else None
            if run_id is None:
                time.sleep(0.3)
                continue
            store = self.store_factory()
            try:
                with self.lock:
                    self.start_one(store, run_id)
            except (AgencoveryError, OSError):
                continue
            finally:
                store.close()  # type: ignore[attr-defined]

    def stop_workers(self) -> None:
        # Sample: Stop the server. Every recovery worker that is still alive gets a kill.
        self.stopping = True
        for process in self.started:
            if process.poll() is None:
                process.kill()


class _Handler(BaseHTTPRequestHandler):
    server: DashboardServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _host_ok(self) -> bool:
        # Sample: Host "127.0.0.1:8765" passes. Host "evil.example" fails.
        name = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        return name in ("127.0.0.1", "localhost", "::1")

    def _send(self, code: int, body: bytes, kind: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, value: Any) -> None:
        self._send(code, json.dumps(value).encode("utf-8"))

    def do_GET(self) -> None:
        # Sample: GET /api/runs returns the status of every run. GET /x returns 404.
        if not self._host_ok():
            self._json(403, {"error": "host"})
            return
        url = urlparse(self.path)
        store = self.server.store_factory()
        try:
            if url.path == "/":
                self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            elif url.path == "/api/runs":
                agent = parse_qs(url.query).get("agent", [""])[0]
                self._json(
                    200, {"runs": self._runs(store, agent), "queued": len(self.server.queue)}
                )
            elif url.path == "/api/review":
                run_id = parse_qs(url.query).get("id", [""])[0]
                self._json(200, self._review(store, run_id))
            elif url.path == "/api/run":
                run_id = parse_qs(url.query).get("id", [""])[0]
                self._json(200, self._timeline(store, run_id))
            else:
                self._json(404, {"error": "not found"})
        except AgencoveryError as error:
            self._json(400, {"error": f"{error.code.value} {error.detail}"})
        finally:
            store.close()  # type: ignore[attr-defined]

    def do_POST(self) -> None:
        # Sample: POST /api/recover with the header and a crashed run starts a worker. Code 202.
        if not self._host_ok() or self.headers.get(CLIENT_HEADER) != "1":
            self._json(403, {"error": "forbidden"})
            return
        if self.path not in ("/api/recover", "/api/recover_all", "/api/resolve"):
            self._json(404, {"error": "not found"})
            return
        size = int(self.headers.get("Content-Length") or 0)
        if size > MAX_BODY:
            self._json(413, {"error": "body too large"})
            return
        store = self.server.store_factory()
        if self.path == "/api/recover_all":
            try:
                self._json(202, {"queued": self.server.queue_all(store)})
            finally:
                store.close()  # type: ignore[attr-defined]
            return
        try:
            body = json.loads(self.rfile.read(size) or b"{}")
            run_id = str(body.get("run_id", ""))
            if self.path == "/api/resolve":
                self._json(200, self._resolve(store, run_id, body))
                return
            with self.server.lock:
                worker = self.server.start_one(store, run_id)
            self._json(202, {"started": run_id, "worker": worker})
        except OSError as error:
            self._json(500, {"error": f"cannot start worker: {error.strerror or error}"})
        except (AgencoveryError, ValueError) as error:
            detail = (
                f"{error.code.value} {error.detail}"
                if isinstance(error, AgencoveryError)
                else "bad json"
            )
            self._json(409 if isinstance(error, AgencoveryError) else 400, {"error": detail})
        finally:
            store.close()  # type: ignore[attr-defined]

    def _review_key(self, store: RunStore, run_id: str) -> str:
        # Sample: Run J-3 has NEEDS_REVIEW for key K1. Get K1. A run without it raises NOT_FOUND.
        events = store.read_events(run_id, tenant=self.server.tenant)
        marks = [e for e in events if e.kind == "NEEDS_REVIEW" and e.effect_key]
        if not marks:
            raise AgencoveryError(ErrorCode.NOT_FOUND, "no review mark")
        return str(marks[-1].effect_key)

    def _review(self, store: RunStore, run_id: str) -> dict[str, Any]:
        # Sample: Run J-3 waits for review. Get the effect key and the 3 allowed decisions.
        return {"effect_key": self._review_key(store, run_id), "decisions": list(DECISIONS)}

    def _resolve(self, store: RunStore, run_id: str, body: dict[str, Any]) -> dict[str, Any]:
        # Sample: Decision NOT_HAPPENED on run J-3 gives state PENDING. Decision FOO gives 409.
        decision = str(body.get("decision", ""))
        if decision not in DECISIONS:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "decision")
        digest = body.get("result_digest") or None
        key = self._review_key(store, run_id)
        if decision == Decision.HAPPENED:
            # Sample: Run J-3 waits for a group of 500 rows. HAPPENED with only a digest gives 409.
            check_answer(
                store, tenant=self.server.tenant, run_id=run_id, effect_key=key, result=None
            )
        store.resolve_review(
            run_id,
            tenant=self.server.tenant,
            effect_key=key,
            decision=Decision(decision),
            actor=self.server.operator,
            evidence_digest=None,
            result_digest=str(digest) if digest else None,
        )
        return {"resolved": run_id, "decision": decision}

    def _runs(self, store: RunStore, agent: str = "") -> list[dict[str, Any]]:
        # Sample: Ten runs in the store give ten dicts in job order.
        # Sample: agent "A-PX" gives only the runs of A-PX.
        now = datetime.now(UTC)
        pairs = store.list_run_ids(self.server.tenant)  # type: ignore[attr-defined]
        found = [describe_run(store, who, run_id, now) for who, run_id in pairs]
        chosen = [s for s in found if not agent or s.principal == agent]
        return [_plain(item) for item in sorted(chosen, key=lambda s: s.code_revision)]

    def _timeline(self, store: RunStore, run_id: str) -> dict[str, Any]:
        # Sample: Run J-5 has 14 events. Get 14 items with seq, generation, kind and key prefix.
        events = store.read_events(run_id, tenant=self.server.tenant)
        return {
            "events": [
                {
                    "seq": e.seq,
                    "generation": e.generation,
                    "kind": e.kind,
                    "key": (e.effect_key or "-")[:8],
                }
                for e in events
            ]
        }


def make_server(
    host: str,
    port: int,
    store_factory: Callable[[], RunStore],
    tenant: str,
    worker_template: str,
    max_parallel: int = DEFAULT_PARALLEL,
    operator: str = "O-DASH",
) -> DashboardServer:
    # Sample: Make the server for tenant T-JOBS on 127.0.0.1 port 0. Read its real port.
    return DashboardServer(
        host, port, store_factory, tenant, worker_template, max_parallel, operator
    )
