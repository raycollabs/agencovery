import inspect
import os

import pytest


def pytest_configure(config: pytest.Config) -> None:
    # Sample: Register the marker slow. The default run skips it. AGC_SLOW=1 runs it.
    config.addinivalue_line("markers", "slow: full kill matrix, skipped unless AGC_SLOW=1")


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # Sample: Collect test_full_kill_matrix_passes with no AGC_SLOW. The test is skipped.
    if os.environ.get("AGC_SLOW") == "1":
        return
    for item in items:
        if "slow" in item.keywords:
            item.add_marker(pytest.mark.skip(reason="slow: set AGC_SLOW=1"))


def pytest_pycollect_makeitem(collector: object, name: str, obj: object) -> object | None:
    # Sample: Collect class KillHarnessTests. Pytest finds its test methods.
    module = getattr(collector, "obj", None)
    if (
        inspect.isclass(obj)
        and module is not None
        and getattr(obj, "__module__", "") == getattr(module, "__name__", "")
        and name[:1].isupper()
    ):
        return pytest.Class.from_parent(collector, name=name)  # type: ignore[arg-type]
    return None
