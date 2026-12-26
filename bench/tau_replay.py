import argparse
import hashlib
import json
import sys
import time
import urllib.request
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agencovery.adapters import Session, open_session
from agencovery.model import EffectClass, ProbeResult, ProbeStatus, RunState, digest_of
from agencovery.store.memory import MemoryStore

COMMIT = "59a200c6d575d595120f1cb70fea53cef0632f6b"
BASE = (
    f"https://raw.githubusercontent.com/sierra-research/tau-bench/{COMMIT}/historical_trajectories"
)
FILES = {
    "gpt-4o-airline.json": "e9e6c0297660c537f83d4fd9c476ce7a9a86ecd2784874b7bfc13be598e37bfa",
    "gpt-4o-retail.json": "df01707894836168ff0ec9616b0bf08f66c7e5afcf313e5fe4f7a2f5c2ec938b",
    "sonnet-35-new-airline.json": (
        "fe62fcd514b855b36f156dd4c3c7748597b392b006aff739b53337a9f3ba94d1"
    ),
    "sonnet-35-new-retail.json": "0df526398e9d2720c32d340815cffb04fe8c4f8a61b1f4f84bf3bb558f760131",
}
WRITES = frozenset(
    {
        "book_reservation",
        "cancel_pending_order",
        "cancel_reservation",
        "exchange_delivered_order_items",
        "modify_pending_order_address",
        "modify_pending_order_items",
        "modify_pending_order_payment",
        "modify_user_address",
        "return_delivered_order_items",
        "send_certificate",
        "update_reservation_baggages",
        "update_reservation_flights",
        "update_reservation_passengers",
    }
)
MODES = (
    "langgraph, target without keys",
    "langgraph, target with keys",
    "agencovery, target without keys or lookup",
    "agencovery, target with lookup",
    "agencovery, target with keys",
)
TENANT = "T-SHOP"


@dataclass(frozen=True)
class Call:
    name: str
    arguments: dict[str, Any]
    result: dict[str, Any]
    write: bool


class Crash(BaseException):
    pass


class Target:
    def __init__(self, *, keys: bool, crash_at: int) -> None:
        self.keys = keys
        self.crash_at = crash_at
        self.rows: list[tuple[int, str]] = []

    def accept(self, index: int, key: str) -> None:
        # Sample: Cancel order #W2378156 at index 7. Store one row. Crash before the answer.
        if not (self.keys and any(found == key for _, found in self.rows)):
            self.rows.append((index, key))
        if index == self.crash_at:
            self.crash_at = -1
            raise Crash

    def probe(self, effect_key: str, request: dict[str, Any]) -> ProbeResult:
        # Sample: Look up the reference of call 7. It has a row. Return FOUND.
        if any(key == effect_key for _, key in self.rows):
            return ProbeResult(ProbeStatus.FOUND, {"recovered": True})
        return ProbeResult(ProbeStatus.NOT_FOUND, {"definitive": True})


def calls_of(messages: list[dict[str, Any]]) -> list[Call]:
    # Sample: Read a chat with get_order_details, a refused cancel and a cancel. Get 2 calls.
    found: list[Call] = []
    pending: list[dict[str, Any]] = []
    for message in messages:
        if message.get("tool_calls"):
            pending = [item["function"] for item in message["tool_calls"]]
        elif message.get("role") == "tool" and pending:
            call = pending.pop(0)
            content = str(message.get("content", ""))
            write = call["name"] in WRITES
            if write and content.startswith("Error"):
                continue
            raw = call["arguments"]
            try:
                parsed = json.loads(content)
            except ValueError:
                parsed = content
            result = parsed if isinstance(parsed, dict) else {"content": parsed}
            arguments = json.loads(raw) if isinstance(raw, str) else raw
            found.append(Call(call["name"], arguments, result, write))
    return found


def run_langgraph(calls: list[Call], target: Target) -> str:
    # Sample: Crash at call 7. Resume the thread. The graph runs call 7 again.
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, START, StateGraph

    def step(state: dict[str, Any]) -> dict[str, Any]:
        index = state["next"]
        if calls[index].write:
            target.accept(index, f"thread-1:{index}")
        return {"next": index + 1, "last": calls[index].result}

    graph: Any = StateGraph(dict)
    graph.add_node("step", step)
    graph.add_edge(START, "step")
    graph.add_conditional_edges("step", lambda s: END if s["next"] >= len(calls) else "step")
    app = graph.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "thread-1"}, "recursion_limit": len(calls) + 5}
    try:
        app.invoke({"next": 0}, config, durability="sync")
    except Crash:
        app.invoke(None, config, durability="sync")
    return "finished"


def _work(session: Session, calls: list[Call], target: Target, safety: EffectClass) -> None:
    state = session.restored_state() or {"next": 0}
    for index in range(int(state["next"]), len(calls)):
        call = calls[index]

        def act(
            arguments: dict[str, Any], effect_key: str, index: int = index, call: Call = call
        ) -> dict[str, Any]:
            if call.write:
                target.accept(index, effect_key)
            return call.result

        kind = safety if call.write else EffectClass.PURE_READ
        session.effect(kind, step=f"{index}:{call.name}")(act)(call.arguments)  # type: ignore[call-arg]
        session.checkpoint_if_due({"next": index + 1})
    session.end()


def run_agencovery(calls: list[Call], target: Target, safety: EffectClass, *, probe: bool) -> str:
    # Sample: Crash at call 7 of an unsafe target with no lookup. The run waits for a review.
    now = [datetime(2026, 12, 26, 10, 0, tzinfo=UTC)]
    store = MemoryStore(lambda: now[0])
    run_id = store.create_run(
        tenant=TENANT,
        request_key="tau",
        spec_digest=digest_of("S-TAU"),
        pins={},
        code_revision="rev-1",
        max_micro_usd=1,
        requester="U-CUSTOMER",
        principal="agent-shop",
    )
    for worker in ("W1", "W2"):
        session = open_session(
            store,
            tenant=TENANT,
            worker=worker,
            code_revisions=["rev-1"],
            reconciler=target if probe else None,
        )
        if session is None:
            break
        try:
            _work(session, calls, target, safety)
        except Crash:
            now[0] += timedelta(seconds=31)
    state = store.get_run(run_id, tenant=TENANT).state
    store.verify_chain(run_id, tenant=TENANT)
    if state == RunState.SUCCEEDED:
        return "finished"
    return "review" if state == RunState.NEEDS_REVIEW else state.value


def run_case(mode: str, calls: list[Call], crash_at: int) -> tuple[str, int, int]:
    # Sample: Crash at call 7 with LangGraph and no key support. Get finished, 1 extra, 0 missing.
    target = Target(keys=mode.endswith("with keys"), crash_at=crash_at)
    if mode.startswith("langgraph"):
        end = run_langgraph(calls, target)
    elif target.keys:
        end = run_agencovery(calls, target, EffectClass.EXTERNAL_IDEMPOTENT, probe=False)
    else:
        lookup = mode.endswith("with lookup")
        end = run_agencovery(calls, target, EffectClass.EXTERNAL_UNSAFE, probe=lookup)
    counts = Counter(index for index, _ in target.rows)
    expected = {i for i, call in enumerate(calls) if call.write}
    extra = sum(counts.values()) - len(counts)
    missing = len(expected - set(counts)) if end == "finished" else 0
    return end, extra, missing


def replay(chats: list[list[dict[str, Any]]]) -> dict[str, Counter[str]]:
    # Sample: Replay one chat with 2 writes. Each mode gets 2 cases.
    totals: dict[str, Counter[str]] = {mode: Counter() for mode in MODES}
    for messages in chats:
        calls = calls_of(messages)
        for crash_at in (i for i, call in enumerate(calls) if call.write):
            for mode in MODES:
                end, extra, missing = run_case(mode, calls, crash_at)
                totals[mode].update({"cases": 1, end: 1, "extra": extra, "missing": missing})
    return totals


def fetch(folder: Path, name: str) -> list[list[dict[str, Any]]]:
    # Sample: Download gpt-4o-airline.json one time. A wrong SHA-256 stops the run.
    path = folder / name
    if not path.is_file():
        folder.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(f"{BASE}/{name}", timeout=60) as answer:  # noqa: S310
            path.write_bytes(answer.read())
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != FILES[name]:
        raise SystemExit(f"wrong digest: {name}")
    return [row["traj"] for row in json.loads(data)]


def main(argv: list[str]) -> int:
    # Sample: Replay each file in its own process. Write one JSON file with the totals.
    top = argparse.ArgumentParser()
    top.add_argument("--data", type=Path, required=True)
    top.add_argument("--out", type=Path, required=True)
    top.add_argument("--parts", type=int, default=8)
    args = top.parse_args(argv)
    started = time.monotonic()
    chats = [chat for name in FILES for chat in fetch(args.data, name)]
    totals: dict[str, Counter[str]] = {mode: Counter() for mode in MODES}
    with ProcessPoolExecutor(args.parts) as pool:
        for part in pool.map(replay, [chats[i :: args.parts] for i in range(args.parts)]):
            for mode, found in part.items():
                totals[mode].update(found)
    from importlib.metadata import version

    summary = {
        "dataset": f"sierra-research/tau-bench@{COMMIT}",
        "licence": "MIT",
        "chats": len(chats),
        "langgraph": version("langgraph"),
        "seconds": round(time.monotonic() - started),
        "modes": {
            mode: {
                key: found.get(key, 0)
                for key in sorted({"cases", "finished", "review", "extra", "missing", *found})
            }
            for mode, found in totals.items()
        },
    }
    args.out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
