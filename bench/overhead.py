from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from agencovery.model import (
    EffectClass,
    Outcome,
    RecoveryPolicy,
    canonical_json,
    digest_of,
    effect_key_for,
)
from agencovery.store.memory import MemoryStore
from agencovery.store.sqlite import SqliteStore
from agencovery.testing.clock import BASE
from bench.report import percentile, refuse_if_provider_key
from bench.scripted_model import ScriptedModel

TENANT = "T-ACME"
STORES = ("memory", "sqlite")
COLUMNS = ("store", "effect", "intent_us", "receipt_us")
MODEL_DELAY_MS = 800
PG_DSN = "AGENCOVERY_TEST_PG_DSN"


def open_store(kind: str, folder: Path) -> Any:
    # Sample: Open sqlite in a folder. Get a store with a frozen clock at 10:00:00.
    if kind == "sqlite":
        return SqliteStore(str(folder / "agc.db"), clock=lambda: BASE)
    if kind == "postgres":
        from agencovery.store.postgres import PostgresStore

        return PostgresStore(os.environ[PG_DSN], schema=f"agc_ovh_{os.getpid()}")
    return MemoryStore(clock=lambda: BASE)


def store_kinds() -> tuple[str, ...]:
    # Sample: Set the PostgreSQL test DSN. Get memory, sqlite and postgres. Without it get two.
    return (*STORES, "postgres") if os.environ.get(PG_DSN) else STORES


def measure(kind: str, effects: int, folder: Path) -> list[dict[str, Any]]:
    # Sample: Write 200 effects of lot-1. Time each intent and each receipt. Get 200 rows.
    schema = f"agc_ovh_{os.getpid()}"
    if kind == "postgres":
        import psycopg

        with psycopg.connect(os.environ[PG_DSN], autocommit=True) as admin:
            admin.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
    store = open_store(kind, folder)
    try:
        run_id = store.create_run(
            tenant=TENANT,
            request_key="B-77",
            spec_digest=digest_of("S-TRADE-CASH"),
            pins={"model": "deepseek-flash"},
            code_revision="rev-a1",
            max_micro_usd=10**12,
            requester="U-ANA",
            principal="A-BOOKER",
            recovery_policy=RecoveryPolicy.ON,
        )
        claim = store.claim(
            tenant=TENANT, worker="W1", code_revisions=["rev-a1"], lease_seconds=3600
        )
        generation = claim.run.generation
        rows: list[dict[str, Any]] = []
        for index in range(effects):
            key = effect_key_for(run_id, 0, f"lot-{index}")
            begin = time.perf_counter()
            store.write_intent(
                run_id,
                generation,
                tenant=TENANT,
                effect_key=key,
                attempt=1,
                safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
                request_digest=digest_of({"order": "B-77", "lot": index}),
                request_payload_digest=None,
                reserve_micro_usd=0,
            )
            middle = time.perf_counter()
            store.write_receipt(
                run_id,
                generation,
                tenant=TENANT,
                effect_key=key,
                attempt=1,
                outcome=Outcome.OK,
                error_class=None,
                result_digest=digest_of({"booking": index}),
                result_payload_digest=None,
                charge_micro_usd=0,
            )
            end = time.perf_counter()
            rows.append(
                {
                    "store": kind,
                    "effect": index,
                    "intent_us": round((middle - begin) * 1e6, 1),
                    "receipt_us": round((end - middle) * 1e6, 1),
                }
            )
        events = store.read_events(run_id, tenant=TENANT)
        size = sum(
            len(canonical_json(dict(e.body))) + len(e.digest) + len(e.prev_digest) for e in events
        )
        rows[0]["log_bytes_total"] = size
        return rows
    finally:
        if kind in ("sqlite", "postgres"):
            store.close()
        if kind == "postgres":
            import psycopg

            with psycopg.connect(os.environ[PG_DSN], autocommit=True) as admin:
                admin.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def summarize(rows: list[dict[str, Any]], effects: int) -> dict[str, Any]:
    # Sample: 200 rows of one store. Get p50 and p95 of intent, receipt and the pair.
    intents = [float(r["intent_us"]) for r in rows]
    receipts = [float(r["receipt_us"]) for r in rows]
    pairs = [a + b for a, b in zip(intents, receipts, strict=True)]
    size = int(rows[0].get("log_bytes_total", 0))
    return {
        "effects": effects,
        "intent_us": {"p50": percentile(intents, 50), "p95": percentile(intents, 95)},
        "receipt_us": {"p50": percentile(receipts, 50), "p95": percentile(receipts, 95)},
        "pair_us": {"p50": percentile(pairs, 50), "p95": percentile(pairs, 95)},
        "log_bytes_per_effect": round(size / effects, 1),
    }


def model_fraction(pair_p50_us: float, turns: int = 10) -> float:
    # Sample: Scripted delay 800 ms per call. Overhead 300 us. The model share is 0.99963.
    scripted = ScriptedModel(["r"], 1, "fixed", MODEL_DELAY_MS)
    delays = [delay for _, delay in scripted.run(turns)]
    model_us = sum(delays) * 1000
    return round(model_us / (model_us + pair_p50_us * turns), 6)


def git_commit() -> str:
    # Sample: Read the commit hash of the repository. Get 40 hex characters or "unknown".
    git = shutil.which("git")
    if git is None:
        return "unknown"
    root = Path(__file__).resolve().parents[1]
    done = subprocess.run(  # noqa: S603
        [git, "rev-parse", "HEAD"], capture_output=True, text=True, cwd=root, check=False
    )
    return done.stdout.strip() if done.returncode == 0 else "unknown"


def environment() -> dict[str, Any]:
    # Sample: Report Python, SQLite version, operating system and CPU count for the repeat rule.
    return {
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "system": f"{platform.system()} {platform.release()}",
        "machine": platform.machine(),
        "cpus": os.cpu_count(),
        "postgres": "measured" if os.environ.get(PG_DSN) else "SKIPPED:no AGENCOVERY_TEST_PG_DSN",
    }


def run_overhead(out: Path, effects: int, commit: str) -> dict[str, Any]:
    # Sample: Run 200 effects on memory and sqlite. Write overhead.csv and overhead.json.
    refuse_if_provider_key(os.environ)
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="agc-overhead-", dir=out))
    rows: list[dict[str, Any]] = []
    summary: dict[str, Any] = {}
    try:
        for kind in store_kinds():
            folder = work / kind
            folder.mkdir()
            part = measure(kind, effects, folder)
            summary[kind] = summarize(part, effects)
            summary[kind]["model_fraction"] = model_fraction(summary[kind]["pair_us"]["p50"])
            rows += part
    finally:
        shutil.rmtree(work, ignore_errors=True)
    with (out / "overhead.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    body = {
        "commit": commit,
        "environment": environment(),
        "model_delay_ms": MODEL_DELAY_MS,
        "stores": summary,
    }
    (out / "overhead.json").write_text(json.dumps(body, sort_keys=True, indent=1), encoding="utf-8")
    return body


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="bench/results")
    parser.add_argument("--effects", type=int, default=200)
    parser.add_argument("--commit", default="")
    args = parser.parse_args(argv)
    body = run_overhead(Path(args.out), args.effects, args.commit or git_commit())
    print(json.dumps(body["stores"], sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
