"""MCP client — connects to the FastMCP server and creates the MCPToolset.

The MCP server can run two ways:

1. **External process (advanced)** — start it yourself with ``sensei-server``
   in a separate terminal. The agent detects the running server on port 8000
   and connects to it, no changes needed.

2. **Auto-start (default)** — if nothing is listening on port 8000, the voice
   agent boots the FastMCP server in-process automatically. One command::

       uv run sensei-agent console

Architecture::

    voice_agent.py
      ├── mcp_client.ensure_mcp_server_running()  ← auto-start if needed
      ├── mcp_client.create_mcp_toolset()         ← connect + wrap tools
      └── Agent(…, tools=[mcp_toolset])           ← LLM calls tools
"""

from __future__ import annotations

import asyncio
import logging
import socket

from livekit.agents import mcp

from sensei.mcp_server import mcp as sensei_mcp

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Server location — port 8000, SSE transport
# ---------------------------------------------------------------------------
MCP_SERVER_HOST = "127.0.0.1"
MCP_SERVER_PORT: int = 8000
MCP_SSE_URL: str = f"http://{MCP_SERVER_HOST}:{MCP_SERVER_PORT}/sse"

# How long to wait for an auto-started server to accept connections
_SERVER_START_TIMEOUT = 10.0


# ---------------------------------------------------------------------------
# Server health checks
# ---------------------------------------------------------------------------

def _is_server_running(
    host: str = MCP_SERVER_HOST,
    port: int = MCP_SERVER_PORT,
    timeout: float = 0.5,
) -> bool:
    """Return True if something is already listening on *host*:*port*."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


async def _wait_for_server(
    task: asyncio.Task[None],
    host: str = MCP_SERVER_HOST,
    port: int = MCP_SERVER_PORT,
    timeout: float = _SERVER_START_TIMEOUT,
) -> None:
    """Wait until *host*:*port* accepts a connection (raises on timeout).

    If the auto-started *task* dies first (e.g. port already bound), the
    real exception is surfaced immediately instead of polling out the
    full timeout.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if task.done():
            try:
                exc = task.exception()
            except asyncio.CancelledError:
                exc = None
            if exc is not None:
                raise RuntimeError(f"In-process MCP server failed to start: {exc}") from exc
            raise RuntimeError("In-process MCP server stopped unexpectedly")

        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), timeout=1.0
            )
            writer.close()
            await writer.wait_closed()
            return
        except (OSError, asyncio.TimeoutError):
            await asyncio.sleep(0.2)
    raise RuntimeError(f"MCP server did not start on {host}:{port} within {timeout}s")


# ---------------------------------------------------------------------------
# Auto-start (fallback when no external server is running)
# ---------------------------------------------------------------------------

async def ensure_mcp_server_running() -> asyncio.Task[None] | None:
    """Make sure an MCP server is reachable on port 8000.

    * If a server is already listening (e.g. started manually via
      ``sensei-server`` in another terminal), returns ``None`` — the
      external process is used.
    * Otherwise starts the FastMCP server in-process as a background
      asyncio task and returns the task (cancel it to shut it down).

    Raises
    ------
    RuntimeError
        If the in-process server fails to start within the timeout.
    """
    if _is_server_running():
        logger.info("MCP server already running on %s — connecting", MCP_SSE_URL)
        return None

    logger.info("No MCP server on %s — starting in-process server…", MCP_SSE_URL)
    task = asyncio.create_task(
        sensei_mcp.run_async(
            transport="sse",
            host=MCP_SERVER_HOST,
            port=MCP_SERVER_PORT,
            log_level="error",  # suppress uvicorn noise
        ),
        name="sensei-mcp-server",
    )

    try:
        await _wait_for_server(task)
    except BaseException:
        # Clean up on ANY exit path (including CancelledError) — never leak
        # the auto-started server task.
        task.cancel()
        try:
            await task
        except BaseException:
            pass
        raise

    logger.info("In-process MCP server is ready on %s", MCP_SSE_URL)
    return task


# ---------------------------------------------------------------------------
# MCPServerHTTP factory
# ---------------------------------------------------------------------------

def create_mcp_server(
    url: str | None = None,
    allowed_tools: list[str] | None = None,
) -> mcp.MCPServerHTTP:
    """Build an ``MCPServerHTTP`` pointing at the FastMCP server.

    Parameters
    ----------
    url : str, optional
        SSE URL.  Defaults to ``http://127.0.0.1:8000/sse``.
    allowed_tools : list of str, optional
        If provided, only these tool names will be exposed.
    """
    return mcp.MCPServerHTTP(
        url=url or MCP_SSE_URL,
        allowed_tools=allowed_tools,
        timeout=30,
        sse_read_timeout=300,
    )


# ---------------------------------------------------------------------------
# Toolset creation — ensures the server is up, then connects
# ---------------------------------------------------------------------------

async def create_mcp_toolset(
    allowed_tools: list[str] | None = None,
    auto_start: bool = True,
) -> mcp.MCPToolset:
    """Create and return an ``MCPToolset`` connected to the MCP server.

    Parameters
    ----------
    allowed_tools : list of str, optional
        If provided, only these tool names will be exposed.
    auto_start : bool, default True
        If no server is listening on port 8000, boot the FastMCP server
        in-process before connecting (see :func:`ensure_mcp_server_running`).

    Raises
    ------
    ConnectionError
        If the MCP server cannot be reached after setup attempts.
    """
    server_task = await ensure_mcp_server_running() if auto_start else None

    mcp_http = create_mcp_server(allowed_tools=allowed_tools)
    toolset = mcp.MCPToolset(id="sensei", mcp_server=mcp_http)
    try:
        await toolset.setup()
    except BaseException as exc:
        if server_task is not None:
            server_task.cancel()
            try:
                await server_task
            except BaseException:
                pass
        # Don't swallow CancelledError — only convert real failures
        if isinstance(exc, Exception):
            raise ConnectionError(
                "Could not reach the SENSEI MCP tool server on port 8000. "
                "Auto-start failed — try running 'sensei-server' in another "
                "terminal first, then start the agent again."
            ) from exc
        raise

    logger.info("MCPToolset ready — connected to MCP server at %s", MCP_SSE_URL)
    return toolset
