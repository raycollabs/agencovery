import inspect

import pytest


def pytest_pycollect_makeitem(collector: object, name: str, obj: object) -> object | None:
    # Sample: Collect class SnapshotDeterminism. Pytest finds its test methods.
    module = getattr(collector, "obj", None)
    if (
        inspect.isclass(obj)
        and module is not None
        and getattr(obj, "__module__", "") == getattr(module, "__name__", "")
        and name[:1].isupper()
    ):
        return pytest.Class.from_parent(collector, name=name)  # type: ignore[arg-type]
    return None
