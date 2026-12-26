import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from examples.trade_booking.worker import forbid_network

import agencovery
from agencovery.cli import main
from agencovery.cli.demo import provider_key_names


@pytest.fixture(autouse=True)
def no_provider_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    # Sample: A developer machine sets OPENAI_API_KEY. The test removes it for this test only.
    for name in provider_key_names(os.environ):
        monkeypatch.delenv(name, raising=False)


def run_demo(folder: Path) -> tuple[int, list[str], float]:
    # Sample: Run the demo in a test folder. Get exit code 0, the printed lines and the seconds.
    lines: list[str] = []
    started = time.monotonic()
    code = main(["demo", "--dir", str(folder)], out=lines.append)
    return code, lines, time.monotonic() - started


def test_demo_finishes_in_60_seconds_without_model_call(tmp_path: Path) -> None:
    # Sample: Run the demo. W1 is killed after lot-1. W2 ends the run. 2 bookings in 60 s or less.
    code, lines, seconds = run_demo(tmp_path)
    assert code == 0
    assert seconds <= 60
    assert "Broker ledger: 2 bookings" in lines
    assert any(line.startswith("Result: 2 bookings, not 3.") for line in lines)


def test_demo_runs_from_an_installed_package(tmp_path: Path) -> None:
    # Sample: Copy the package only. Run "agencovery demo" outside the checkout. Get 2 bookings.
    site = tmp_path / "site"
    package = Path(agencovery.__file__).parent
    shutil.copytree(package, site / "agencovery", ignore=shutil.ignore_patterns("__pycache__"))
    env = {**os.environ, "PYTHONPATH": str(site)}
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "agencovery.cli", "demo", "--dir", str(tmp_path / "work")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Broker ledger: 2 bookings" in done.stdout


def test_demo_timeline_shows_restore_and_one_retry_of_lot_1(tmp_path: Path) -> None:
    # Sample: The timeline of W2 has RESTORED, EFFECT_RESOLVED and RESUMED. The run has 1 resume.
    _, lines, _ = run_demo(tmp_path)
    text = "\n".join(lines)
    for kind in ("g2 CLAIMED", "g2 RESTORED", "g2 EFFECT_RESOLVED", "g2 RESUMED"):
        assert kind in text
    assert "Run state: SUCCEEDED after 1 resume" in lines


def test_demo_leaves_no_folder_behind(tmp_path: Path) -> None:
    # Sample: Run the demo in a test folder. After the demo the folder holds no entry.
    run_demo(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_demo_refuses_to_start_when_a_provider_key_is_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Sample: Set OPENAI_API_KEY. The demo prints an error, returns 2 and makes no folder.
    monkeypatch.setenv("OPENAI_API_KEY", "test-value")
    code, lines, _ = run_demo(tmp_path)
    assert code == 2
    assert "OPENAI_API_KEY" in lines[0]
    assert list(tmp_path.iterdir()) == []


def test_worker_refuses_a_network_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    # Sample: Turn the network off in a worker. A connect to demo.invalid port 80 raises OSError.
    monkeypatch.setattr(socket.socket, "connect", socket.socket.connect)
    monkeypatch.setattr(socket, "create_connection", socket.create_connection)
    forbid_network()
    with pytest.raises(OSError, match="network is off"):
        socket.create_connection(("demo.invalid", 80))


def test_demo_and_benchmark_share_one_key_rule() -> None:
    # Sample: Names MISTRAL_API_KEY and OPENAI_TOKEN both count as keys. PATH does not.
    from bench.report import refuse_if_provider_key

    env = {"MISTRAL_API_KEY": "x", "OPENAI_TOKEN": "y", "PATH": "z", "GROQ_API_KEY": ""}
    assert provider_key_names(env) == ["MISTRAL_API_KEY", "OPENAI_TOKEN"]
    for name in provider_key_names(env):
        with pytest.raises(RuntimeError):
            refuse_if_provider_key({name: env[name]})
    refuse_if_provider_key({"PATH": "z"})


def test_demo_makes_a_missing_folder(tmp_path: Path) -> None:
    # Sample: --dir names tmp/new/sub, which does not exist. The demo makes it and exits 0.
    code, lines, _ = run_demo(tmp_path / "new" / "sub")
    assert code == 0
    assert "Broker ledger: 2 bookings" in lines
