import contextlib
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agencovery.adapters import open_session
from agencovery.blob.filesystem import FilesystemBlobStore
from agencovery.cli import main
from agencovery.engine.recovery import recover
from agencovery.model import EffectClass, digest_of
from agencovery.store.sqlite import SqliteStore

TENANT = "T-ACME"
REV = "rev-a1"


class Clock:
    def __init__(self) -> None:
        # Sample: Start at 2026-12-04 10:00:00 UTC. Advance 31 s. Read 10:00:31.
        self.now = datetime(2026, 12, 4, 10, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


class Crash(BaseException):
    pass


def url_of(path: Path) -> str:
    # Sample: Give the file agc.db in a test folder. Get a URL that starts with "sqlite:///".
    return f"sqlite:///{path.as_posix()}"


def make_run(path: Path, request_key: str = "trade-0042", tenant: str = TENANT) -> tuple[str, str]:
    # Sample: Make run R-TRADE-0042 for T-ACME in a new file. Book lot-1 with a private memo.
    store = SqliteStore(str(path), clock=Clock())
    run_id = store.create_run(
        tenant=tenant,
        request_key=request_key,
        spec_digest=digest_of("S-TRADE-CASH"),
        pins={"model": "m-1"},
        code_revision=REV,
        max_micro_usd=100_000,
        requester="U-ANA",
        principal="agent-trade",
    )
    session = open_session(store, tenant=tenant, worker="W1", code_revisions=[REV])
    assert session is not None
    book = session.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(
        lambda lot, memo: {"booking": 1, "lot": lot}
    )
    book("lot-1", "PRIVATE-MEMO-TEXT")
    session.end()
    store.close()
    return tenant, run_id


def run_cli(*argv: str) -> tuple[int, list[str]]:
    # Sample: Run "runs --all". Get exit code 0 and the printed lines.
    lines: list[str] = []
    code = main(list(argv), out=lines.append)
    return code, lines


def test_runs_all_lists_each_run_with_state(tmp_path: Path) -> None:
    # Sample: A file holds R-TRADE-0042 in state SUCCEEDED. "runs --all" prints one line for it.
    db = tmp_path / "agc.db"
    _, run_id = make_run(db)
    code, lines = run_cli("runs", "--store", url_of(db), "--all")
    assert code == 0
    assert len(lines) == 1
    assert lines[0].startswith(f"{run_id} {TENANT} SUCCEEDED")


def test_runs_with_run_id_and_no_tenant_is_refused(tmp_path: Path) -> None:
    # Sample: Ask for R-TRADE-0042 with no tenant. Get exit code 2.
    db = tmp_path / "agc.db"
    _, run_id = make_run(db)
    code, _ = run_cli("runs", "--store", url_of(db), run_id)
    assert code == 2


def test_inspect_prints_events_and_effects_and_no_payload_text(tmp_path: Path) -> None:
    # Sample: Inspect a run that booked lot-1 with a memo. The output has events. No memo text.
    db = tmp_path / "agc.db"
    tenant, run_id = make_run(db)
    code, lines = run_cli("inspect", "--store", url_of(db), "--tenant", tenant, run_id)
    text = "\n".join(lines)
    assert code == 0
    assert "EFFECT_INTENT" in text
    assert "effect " in text
    assert "PRIVATE-MEMO-TEXT" not in text


def test_inspect_of_wrong_tenant_gives_exit_2(tmp_path: Path) -> None:
    # Sample: Inspect R-TRADE-0042 as T-BETA. Get RUN_NOT_FOUND and exit code 2.
    db = tmp_path / "agc.db"
    _, run_id = make_run(db)
    code, _ = run_cli("inspect", "--store", url_of(db), "--tenant", "T-BETA", run_id)
    assert code == 2


def test_resolve_settles_a_review_and_the_run_goes_to_pending(tmp_path: Path) -> None:
    # Sample: Email E-9 crashes with no probe. O-7 says HAPPENED. The run is PENDING.
    db = tmp_path / "agc.db"
    clock = Clock()
    store = SqliteStore(str(db), clock=clock)
    run_id = store.create_run(
        tenant=TENANT,
        request_key="mail-9",
        spec_digest=digest_of("S-MAIL"),
        pins={},
        code_revision=REV,
        max_micro_usd=0,
        requester="U-ANA",
        principal="agent-mail",
    )
    first = open_session(store, tenant=TENANT, worker="W1", code_revisions=[REV])
    assert first is not None

    def send(to: str) -> dict[str, object]:
        raise Crash()

    with contextlib.suppress(Crash):
        first.effect(EffectClass.EXTERNAL_UNSAFE, step="email-9")(send)("desk-9")
    clock.now += timedelta(seconds=31)
    waiting = recover(store, tenant=TENANT, worker="W2", code_revisions=[REV])
    assert waiting is not None
    key = store.read_effects(run_id, tenant=TENANT)[0].effect_key
    store.close()
    code, lines = run_cli(
        "resolve",
        "--store",
        url_of(db),
        "--tenant",
        TENANT,
        "--run",
        run_id,
        "--key",
        key,
        "--decision",
        "HAPPENED",
        "--actor",
        "O-7",
        "--result-json",
        '{"sent": true}',
    )
    assert code == 0
    assert lines == [f"resolved {run_id} state=PENDING"]


def test_migrate_new_file_then_again_changes_nothing(tmp_path: Path) -> None:
    # Sample: Migrate a new file. Print 0 -> 2. Migrate again. Print 2 -> 2.
    url = url_of(tmp_path / "new.db")
    first = run_cli("migrate", "--store", url)
    second = run_cli("migrate", "--store", url)
    assert first[1][0].startswith("migrated 0 -> ")
    assert second[1][0].split(" ")[1] == second[1][0].split(" ")[3]


def test_unknown_store_scheme_gives_exit_2() -> None:
    # Sample: Open "ftp://host/x". Get STORE_UNAVAILABLE and exit code 2.
    assert run_cli("runs", "--store", "ftp://host/x")[0] == 2


def test_missing_store_argument_gives_exit_2() -> None:
    # Sample: Run "runs" with no --store and no variable. Get exit code 2.
    os.environ.pop("AGENCOVERY_STORE", None)
    assert run_cli("runs")[0] == 2


def blob_folder(tmp_path: Path, age_seconds: int) -> tuple[Path, str]:
    # Sample: Put blob "orphan" in a folder. Set its file time 2 hours back. Get folder and digest.
    root = tmp_path / "blobs"
    digest = FilesystemBlobStore(root).put(b"orphan snapshot of B-77")
    stamp = time.time() - age_seconds
    os.utime(root / digest[:2] / digest, (stamp, stamp))
    return root, digest


def test_sweep_without_complete_deletes_no_blob(tmp_path: Path) -> None:
    # Sample: A 2 hour old orphan blob and no --complete. The blob stays. Report kept=1.
    db = tmp_path / "agc.db"
    tenant, run_id = make_run(db)
    root, digest = blob_folder(tmp_path, 7200)
    code, lines = run_cli(
        "sweep", "--store", url_of(db), "--run", f"{tenant}:{run_id}", "--blobs", str(root)
    )
    assert code == 0
    assert FilesystemBlobStore(root).exists(digest)
    assert "blobs deleted=0 missing=0 kept=1 complete=False" in lines


def test_sweep_with_complete_deletes_an_old_orphan_blob(tmp_path: Path) -> None:
    # Sample: A 2 hour old orphan blob and --complete. The blob goes. Report deleted=1.
    db = tmp_path / "agc.db"
    make_run(db)
    root, digest = blob_folder(tmp_path, 7200)
    code, lines = run_cli(
        "sweep",
        "--store",
        url_of(db),
        "--all-runs",
        "--blobs",
        str(root),
        "--complete",
    )
    assert code == 0
    assert not FilesystemBlobStore(root).exists(digest)
    assert "blobs deleted=1 missing=0 kept=0 complete=True" in lines


def test_sweep_keeps_a_young_orphan_blob_even_with_complete(tmp_path: Path) -> None:
    # Sample: A 5 minute old orphan blob and --complete. The blob stays inside the grace time.
    db = tmp_path / "agc.db"
    tenant, run_id = make_run(db)
    root, digest = blob_folder(tmp_path, 300)
    run_cli(
        "sweep",
        "--store",
        url_of(db),
        "--run",
        f"{tenant}:{run_id}",
        "--blobs",
        str(root),
        "--complete",
    )
    assert FilesystemBlobStore(root).exists(digest)


def test_sweep_blobs_without_run_list_is_refused(tmp_path: Path) -> None:
    # Sample: Sweep with a blob folder and no run. Get BAD_ARGUMENT, exit code 2. The blob stays.
    db = tmp_path / "agc.db"
    make_run(db)
    root, digest = blob_folder(tmp_path, 7200)
    code, _ = run_cli("sweep", "--store", url_of(db), "--blobs", str(root), "--complete")
    assert code == 2
    assert FilesystemBlobStore(root).exists(digest)


def test_sweep_all_runs_reads_the_run_list_from_the_store(tmp_path: Path) -> None:
    # Sample: A file holds 2 runs. "sweep --all-runs" reports no mismatch for both.
    db = tmp_path / "agc.db"
    make_run(db, "trade-0042")
    make_run(db, "trade-0043", "T-BETA")
    code, lines = run_cli("sweep", "--store", url_of(db), "--all-runs")
    assert code == 0
    assert not any(line.startswith("mismatch") for line in lines)


def run_cli_err(*argv: str) -> tuple[int, str]:
    # Sample: Run a bad command. Get exit code 2 and the text on stderr. No traceback.
    import contextlib
    import io

    buffer = io.StringIO()
    with contextlib.redirect_stderr(buffer):
        code, _ = run_cli(*argv)
    return code, buffer.getvalue()


def test_sweep_run_without_colon_gives_bad_argument(tmp_path: Path) -> None:
    # Sample: Give --run T-ACME with no run id. Get exit 2 and BAD_ARGUMENT. No traceback.
    db = tmp_path / "agc.db"
    make_run(db)
    code, err = run_cli_err("sweep", "--store", url_of(db), "--run", TENANT)
    assert code == 2
    assert "BAD_ARGUMENT" in err
    assert "Traceback" not in err


def test_resolve_bad_decision_gives_bad_argument(tmp_path: Path) -> None:
    # Sample: Give --decision BOGUS. Get exit 2 with BAD_ARGUMENT and the name --decision.
    db = tmp_path / "agc.db"
    tenant, run_id = make_run(db)
    base = ["resolve", "--store", url_of(db), "--tenant", tenant, "--run", run_id]
    base += ["--key", "K", "--actor", "O-7"]
    code, err = run_cli_err(*base, "--decision", "BOGUS")
    assert (code, "BAD_ARGUMENT" in err, "--decision" in err) == (2, True, True)


def test_resolve_bad_stop_state_gives_bad_argument(tmp_path: Path) -> None:
    # Sample: Give --stop-state NOPE. Get exit 2 with BAD_ARGUMENT and the name --stop-state.
    db = tmp_path / "agc.db"
    tenant, run_id = make_run(db)
    base = ["resolve", "--store", url_of(db), "--tenant", tenant, "--run", run_id]
    base += ["--key", "K", "--actor", "O-7", "--decision", "HAPPENED"]
    code, err = run_cli_err(*base, "--stop-state", "NOPE")
    assert (code, "BAD_ARGUMENT" in err, "--stop-state" in err) == (2, True, True)


def test_resolve_bad_result_json_gives_bad_argument(tmp_path: Path) -> None:
    # Sample: Give --result-json "{bad". Get exit 2 with BAD_ARGUMENT. No traceback.
    db = tmp_path / "agc.db"
    tenant, run_id = make_run(db)
    base = ["resolve", "--store", url_of(db), "--tenant", tenant, "--run", run_id]
    base += ["--key", "K", "--actor", "O-7", "--decision", "HAPPENED"]
    code, err = run_cli_err(*base, "--result-json", "{bad")
    assert (code, "BAD_ARGUMENT" in err, "Traceback" in err) == (2, True, False)


def test_complete_with_a_partial_run_list_is_refused_and_deletes_nothing(tmp_path: Path) -> None:
    # Sample: Two runs, one blob each. Sweep --run T-BETA:R --complete. Get exit 2. Both blobs stay.
    db = tmp_path / "agc.db"
    make_run(db)
    _, beta = make_run(db, request_key="trade-0043", tenant="T-BETA")
    blobs = tmp_path / "blobs"
    store = FilesystemBlobStore(blobs)
    store.put(b"CHECKPOINT-OF-ACME")
    store.put(b"CHECKPOINT-OF-BETA")
    before = sorted(p.name for p in blobs.rglob("*") if p.is_file())
    args = ["sweep", "--store", url_of(db), "--blobs", str(blobs), "--grace", "0", "--complete"]
    code, err = run_cli_err(*args, "--run", f"T-BETA:{beta}")
    assert (code, "BAD_ARGUMENT" in err) == (2, True)
    code, err = run_cli_err(*args)
    assert (code, "BAD_ARGUMENT" in err) == (2, True)
    assert before == sorted(p.name for p in blobs.rglob("*") if p.is_file())


def test_negative_grace_is_refused(tmp_path: Path) -> None:
    # Sample: Give --grace -5. Get exit 2 and BAD_ARGUMENT.
    db = tmp_path / "agc.db"
    make_run(db)
    code, err = run_cli_err("sweep", "--store", url_of(db), "--all-runs", "--grace=-5")
    assert (code, "BAD_ARGUMENT" in err) == (2, True)


def test_migrate_refuses_a_relative_sqlite_form(tmp_path: Path, monkeypatch: object) -> None:
    # Sample: Give "sqlite:rel.db". Get exit 2. No file named sqlite is made.
    import os

    os.chdir(tmp_path)
    code, err = run_cli_err("migrate", "--store", "sqlite:rel.db")
    assert (code, "BAD_ARGUMENT" in err) == (2, True)
    assert list(tmp_path.iterdir()) == []


def test_missing_store_message_goes_to_stderr() -> None:
    # Sample: Run "runs" with no store. Exit 2. The message is on stderr. Stdout stays empty.
    lines: list[str] = []
    import contextlib
    import io

    buffer = io.StringIO()
    with contextlib.redirect_stderr(buffer):
        code = main(["runs"], out=lines.append)
    assert (code, lines, "--store" in buffer.getvalue()) == (2, [], True)


def test_runs_all_with_tenant_lists_only_that_tenant(tmp_path: Path) -> None:
    # Sample: Two tenants in one file. "runs --all --tenant T-BETA" prints one line for T-BETA.
    db = tmp_path / "agc.db"
    make_run(db)
    make_run(db, request_key="trade-0043", tenant="T-BETA")
    code, lines = run_cli("runs", "--store", url_of(db), "--all", "--tenant", "T-BETA")
    assert code == 0
    assert len(lines) == 1
    assert " T-BETA " in lines[0]


def test_huge_grace_and_bad_blobs_folder_are_refused(tmp_path: Path) -> None:
    # Sample: --grace 99999999999999999999 and --blobs of a file give exit 2. No folder is made.
    db = tmp_path / "agc.db"
    make_run(db)
    base = ["sweep", "--store", url_of(db), "--all-runs"]
    code, err = run_cli_err(*base, "--grace", "99999999999999999999")
    assert (code, "BAD_ARGUMENT" in err, "Traceback" in err) == (2, True, False)
    a_file = tmp_path / "plain.txt"
    a_file.write_text("x", encoding="ascii")
    code, err = run_cli_err(*base, "--blobs", str(a_file))
    assert (code, "BAD_ARGUMENT" in err) == (2, True)
    missing = tmp_path / "nowhere"
    code, err = run_cli_err(*base, "--blobs", str(missing))
    assert (code, "BAD_ARGUMENT" in err, missing.exists()) == (2, True, False)


def test_relative_sqlite_form_is_refused_by_every_command(tmp_path: Path) -> None:
    # Sample: "inspect --store sqlite:rel.db" gives exit 2. No file named sqlite is made.
    import os

    os.chdir(tmp_path)
    for argv in (
        ("runs", "--all"),
        ("inspect", "--tenant", TENANT, "R-1"),
        ("sweep", "--all-runs"),
        (
            "resolve",
            "--tenant",
            TENANT,
            "--run",
            "R-1",
            "--key",
            "K",
            "--decision",
            "STOP",
            "--actor",
            "O-7",
        ),
    ):
        code, err = run_cli_err(argv[0], "--store", "sqlite:rel.db", *argv[1:])
        assert (code, "BAD_ARGUMENT" in err) == (2, True)
    assert list(tmp_path.iterdir()) == []
