from __future__ import annotations

import pytest

from agencovery.model import AgencoveryError, ErrorCode
from agencovery.registry import AdapterDescriptor, Registry


def descriptor(name: str) -> AdapterDescriptor:
    # Sample: Make the descriptor "memory-b" for port RunStore and scheme "memory".
    return AdapterDescriptor(
        name=name,
        port="RunStore",
        version="0.0.0.dev0",
        capabilities=frozenset({"volatile"}),
        schemes=("memory",),
        factory=lambda url: None,
    )


class TestRegistry:
    def test_registry_refuses_duplicate_scheme(self) -> None:
        # Sample: Register "memory" for scheme memory. Register "memory-b" for it. Get BAD_ARGUMENT.
        registry = Registry()
        registry.register(descriptor("memory"))
        with pytest.raises(AgencoveryError) as caught:
            registry.register(descriptor("memory-b"))
        assert caught.value.code == ErrorCode.BAD_ARGUMENT
        assert registry.names() == ["memory"]
