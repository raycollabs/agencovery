import tomllib
from pathlib import Path
from unittest import TestCase

from agencovery import __version__
from agencovery.store import memory
from agencovery.store.postgres import store as postgres
from agencovery.store.sqlite import store as sqlite


class PackageVersion(TestCase):
    def test_runtime(self) -> None:
        # Sample: Read 0.5.0 from the project. Check the runtime and three bundled adapters.
        with (Path(__file__).parents[1] / "pyproject.toml").open("rb") as stream:
            declared = tomllib.load(stream)["project"]["version"]
        self.assertEqual(__version__, declared)
        for module in (memory, sqlite, postgres):
            self.assertEqual(module.DESCRIPTOR.version, declared)
