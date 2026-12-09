import importlib
from typing import Any

from agencovery.mcp.tools import READ_TOOL_NAMES, ReadTools
from agencovery.model import AgencoveryError, ErrorCode

SDK_MODULE = "mcp.server.fastmcp"


def build_server(tools: ReadTools, name: str = "agencovery") -> Any:
    # Sample: The SDK is missing. Raise UNKNOWN_ADAPTER with the hint "install agencovery[mcp]".
    try:
        module = importlib.import_module(SDK_MODULE)
    except ImportError:
        raise AgencoveryError(
            ErrorCode.UNKNOWN_ADAPTER, "mcp sdk missing: install agencovery[mcp]"
        ) from None
    server = module.FastMCP(name)
    for tool_name in READ_TOOL_NAMES:
        server.tool(name=tool_name)(getattr(tools, tool_name))
    return server
