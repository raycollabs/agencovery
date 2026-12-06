import inspect

import pytest


def pytest_pycollect_makeitem(collector: object, name: str, obj: object) -> object | None:
    # Sample: Collect class ExportGateInput. Pytest finds its test methods.
    if inspect.isclass(obj) and name.startswith("ExportGate"):
        return pytest.Class.from_parent(collector, name=name)  # type: ignore[arg-type]
    return None
