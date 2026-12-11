import multiprocessing
from pathlib import Path

from agencovery.store.sqlite import SqliteStore


def open_store(
    path: str, gate: "multiprocessing.synchronize.Barrier", out: "multiprocessing.Queue[str]"
) -> None:
    # Sample: 8 processes wait at the gate. All open the new file together. Each reports ok.
    gate.wait()
    try:
        SqliteStore(path).close()
        out.put("ok")
    except Exception as error:
        out.put(f"{type(error).__name__}: {error}")


class TestFirstOpen:
    def test_eight_processes_open_a_new_file_together(self, tmp_path: Path) -> None:
        # Sample: Open a new agc.db from 8 processes together. All 8 report ok. None reports locked.
        context = multiprocessing.get_context("spawn")
        gate = context.Barrier(8)
        out: multiprocessing.Queue[str] = context.Queue()
        path = str(tmp_path / "agc.db")
        processes = [context.Process(target=open_store, args=(path, gate, out)) for _ in range(8)]
        for process in processes:
            process.start()
        results = [out.get(timeout=120) for _ in processes]
        for process in processes:
            process.join(timeout=30)
        assert results == ["ok"] * 8, results
