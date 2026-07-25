"""MCP client — runs the FastMCP server in-process and creates the MCPToolset.

Architecture::

    voice_agent.py
      │
      ├── mcp_client.create_mcp_background_server()  ← starts FastMCP as async task
      ├── mcp_client.create_mcp_server()              ← builds MCPServerHTTP
      ├── MCPToolset(id="sensei", mcp_server=…)      ← LiveKit's new API
      └── Agent(…, tools=[mcp_toolset])               ← LiveKit handles discovery & calls

"""

from __future__ import annotations

import asyncio
import logging

from livekit.agents import mcp

from sensei.mcp_server import mcp as sensei_mcp

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------
MCP_SERVER_HOST = "127.0.0.1"
MCP_SERVER_PORT = 8000
MCP_SSE_URL = f"http://{MCP_SERVER_HOST}:{MCP_SERVER_PORT}/sse"


# ---------------------------------------------------------------------------
# In-process server runner
# ---------------------------------------------------------------------------

async def create_mcp_background_server() -> asyncio.Task[None]:
    """Start the FastMCP server as a background asyncio task.

    The server runs in the same process (no subprocess overhead) and
    communicates over SSE on ``http://{host}:{port}``.

    Call ``task.cancel()`` to shut it down.
    """
    logger.info("Starting in-process MCP server on %s:%s …", MCP_SERVER_HOST, MCP_SERVER_PORT)

    task = asyncio.create_task(
        sensei_mcp.run_async(
            transport="sse",
            host=MCP_SERVER_HOST,
            port=MCP_SERVER_PORT,
            log_level="error",  # suppress uvicorn noise
        ),
        name="sensei-mcp-server",
    )

    # Wait for the server to start listening (poll with timeout)
    await _wait_for_server(MCP_SERVER_HOST, MCP_SERVER_PORT, timeout=8.0)

    if task.done():
        exc = task.exception()
        logger.error("MCP server task failed early: %s", exc)
        raise RuntimeError(f"MCP server failed to start: {exc}") from exc

    logger.info("In-process MCP server is ready")
    return task


async def _wait_for_server(host: str, port: int, timeout: float = 5.0) -> None:
    """Wait until the server is listening on *host*:*port*."""
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), timeout=2.0
            )
            writer.close()
            return
        except (OSError, asyncio.TimeoutError):
            await asyncio.sleep(0.3)
    raise RuntimeError(f"MCP server did not start on {host}:{port} within {timeout}s")


# ---------------------------------------------------------------------------
# MCPServerHTTP factory
# ---------------------------------------------------------------------------

def create_mcp_server(
    url: str = MCP_SSE_URL,
    allowed_tools: list[str] | None = None,
) -> mcp.MCPServerHTTP:
    """Build an ``MCPServerHTTP`` pointing at our FastMCP server.

    LiveKit's ``MCPToolset`` wraps this and passes it to the ``Agent``.
    """
    return mcp.MCPServerHTTP(
        url=url,
        allowed_tools=allowed_tools,
        timeout=10,
        sse_read_timeout=300,
    )


# ---------------------------------------------------------------------------
# Convenience — start server + create toolset in one shot
# ---------------------------------------------------------------------------

async def create_mcp_toolset(
    server_task: asyncio.Task[None],
    allowed_tools: list[str] | None = None,
) -> mcp.MCPToolset | None:
    """Given a running MCP server task, create and return an ``MCPToolset``.

    Returns ``None`` if the server failed to start.
    """
    if server_task.done():
        logger.error("Cannot create toolset: MCP server task is done")
        return None

    mcp_http = create_mcp_server(allowed_tools=allowed_tools)
    toolset = mcp.MCPToolset(id="sensei", mcp_server=mcp_http)
    await toolset.setup()
    logger.info("MCPToolset ready — tools available to Agent")
    return toolset