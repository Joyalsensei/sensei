"""FastMCP server — exposes SENSEI's tools over SSE transport.

Every tool uses a **free API that requires no key or registration**.
Tools are defined in ``src/sensei/tools/`` — each module registers its
tools via a ``register(mcp)`` function (currently ~46 tools).

Run with::

    sensei-server
    # or
    python -m sensei --server
"""

from __future__ import annotations

from fastmcp import FastMCP
from sensei.tools import register_all_tools

# Create the MCP server instance
mcp = FastMCP("sensei-server")

# Register all tools from the tools/ package
register_all_tools(mcp)


def main() -> None:
    """Run the MCP server with SSE transport on 127.0.0.1:8000.

    Run this in a separate terminal BEFORE starting the voice agent::

        sensei-server
    """
    print("[SENSEI] MCP Server starting on http://127.0.0.1:8000/sse ...")
    mcp.run(transport="sse", host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
