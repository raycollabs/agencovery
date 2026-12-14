import argparse
import os
import sys
from collections.abc import Callable
from pathlib import Path

from agencovery.cli import commands
from agencovery.model import AgencoveryError, ErrorCode

STORE_ENV = "AGENCOVERY_STORE"
MAX_GRACE_SECONDS = 365 * 86400


def parser() -> argparse.ArgumentParser:
    # Sample: Parse "inspect R-1 --tenant T-ACME". Get command inspect and tenant T-ACME.
    top = argparse.ArgumentParser(prog="agencovery")
    sub = top.add_subparsers(dest="command", required=True)

    def add(name: str) -> argparse.ArgumentParser:
        one = sub.add_parser(name)
        one.add_argument("--store", default=os.environ.get(STORE_ENV))
        return one

    one = add("runs")
    one.add_argument("--tenant")
    one.add_argument("--all", action="store_true", dest="every")
    one.add_argument("run_ids", nargs="*")
    one = add("inspect")
    one.add_argument("--tenant", required=True)
    one.add_argument("run_id")
    one = add("status")
    one.add_argument("--tenant")
    one.add_argument("--agent", help="select the runs of one principal")
    one = add("check")
    one.add_argument("--tenant")
    one.add_argument("--batch")
    one.add_argument("--agent", help="select the runs of one principal")
    one.add_argument("--max-crashed", type=int, default=0, dest="max_crashed")
    one.add_argument("--max-review", type=int, default=0, dest="max_review")
    one.add_argument("--format", choices=["text", "json", "prom"], default="text", dest="form")
    one.add_argument("--on-alert", dest="on_alert")
    one = add("report")
    one.add_argument("--tenant")
    one.add_argument("--batch")
    one.add_argument("--agent", help="select the runs of one principal")
    one.add_argument("--out", type=Path)
    one = add("recover")
    one.add_argument("--tenant", required=True)
    one.add_argument("--run", required=True)
    one.add_argument("--worker-cmd", required=True, dest="worker_cmd")
    one = add("dashboard")
    one.add_argument("--tenant", required=True)
    one.add_argument("--worker-cmd", required=True, dest="worker_cmd")
    one.add_argument("--port", type=int, default=8765)
    one.add_argument("--max-parallel", type=int, default=8, dest="max_parallel")
    one = add("resolve")
    one.add_argument("--tenant", required=True)
    one.add_argument("--run", required=True)
    one.add_argument("--key", required=True)
    one.add_argument("--decision", required=True)
    one.add_argument("--actor", required=True)
    one.add_argument("--result-json")
    one.add_argument("--stop-state", default="FAILED")
    one = add("sweep")
    one.add_argument("--run", action="append", default=[], help="TENANT:RUN_ID")
    one.add_argument("--all-runs", action="store_true")
    one.add_argument("--blobs", type=Path)
    one.add_argument("--grace", type=int, default=3600)
    one.add_argument("--complete", action="store_true")
    add("migrate")
    sub.add_parser("demo").add_argument("--dir", type=Path)
    return top


def _run_pairs(values: list[str]) -> list[tuple[str, str]]:
    # Sample: Read "T-ACME:R-1". Get ("T-ACME", "R-1").
    # Sample: Read "T-ACME". Raise BAD_ARGUMENT with detail "--run".
    pairs = []
    for value in values:
        tenant, _, run_id = value.partition(":")
        if not tenant or not run_id:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "--run needs TENANT:RUN_ID")
        pairs.append((tenant, run_id))
    return pairs


def _check_sweep(args: argparse.Namespace) -> None:
    # Sample: Give --complete with --run T-BETA:R-1. Raise BAD_ARGUMENT.
    if not 0 <= args.grace <= MAX_GRACE_SECONDS:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "--grace must be 0 to 365 days")
    if args.blobs is not None and not args.blobs.is_dir():
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "--blobs must be an existing folder")
    if args.complete and (args.run or not args.all_runs):
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "--complete needs --all-runs and no --run")


def main(argv: list[str] | None = None, out: Callable[[str], None] = print) -> int:
    # Sample: Run "migrate --store sqlite:///x.db". Print one line. Return 0.
    args = parser().parse_args(sys.argv[1:] if argv is None else argv)
    if args.command == "demo":
        from agencovery.cli.demo import run_demo

        return run_demo(out, args.dir)
    if not args.store:
        print(f"error: give --store or set {STORE_ENV}", file=sys.stderr)
        return 2
    try:
        if args.command == "migrate":
            return commands.run_migrate(args.store, out)
        store = commands.open_store(args.store)
        if args.command == "runs":
            return commands.run_runs(store, args.tenant, args.run_ids, args.every, out)
        if args.command == "dashboard":
            return commands.run_dashboard(
                args.store, args.tenant, args.worker_cmd, args.port, args.max_parallel, out
            )
        if args.command == "status":
            return commands.run_status(store, args.tenant, out, args.agent)
        if args.command == "check":
            from agencovery.engine.check import CheckLimits

            limits = CheckLimits(args.max_crashed, args.max_review)
            return commands.run_check(
                store, args.tenant, args.batch, limits, args.form, args.on_alert, out, args.agent
            )
        if args.command == "report":
            return commands.run_report(store, args.tenant, args.batch, args.out, out, args.agent)
        if args.command == "recover":
            return commands.run_recover(store, args.tenant, args.run, args.worker_cmd, out)
        if args.command == "inspect":
            return commands.run_inspect(store, args.tenant, args.run_id, out)
        if args.command == "resolve":
            return commands.run_resolve(
                store,
                tenant=args.tenant,
                run_id=args.run,
                effect_key=args.key,
                decision=args.decision,
                actor=args.actor,
                result_json=args.result_json,
                stop_state=args.stop_state,
                out=out,
            )
        _check_sweep(args)
        pairs = _run_pairs(args.run)
        if args.all_runs:
            pairs += commands.run_pairs(store, None, [], True)
        return commands.run_sweep(
            store,
            runs=pairs,
            blob_root=args.blobs,
            grace_seconds=args.grace,
            complete=args.complete,
            out=out,
        )
    except AgencoveryError as error:
        print(f"error: {error.code.value} {error.detail}", file=sys.stderr)
        return 2
