"""FastMCP server — exposes SENSEI's tools over SSE transport.

Run with:
    sensei-server
    # or
    python -m sensei --server
"""

from datetime import datetime

from fastmcp import FastMCP

# ---------------------------------------------------------------------------
# Create the MCP server
# ---------------------------------------------------------------------------
mcp = FastMCP("sensei-server")


# ---------------------------------------------------------------------------
# Tools — add one at a time per Phase 2 rule
# ---------------------------------------------------------------------------
@mcp.tool()
def get_time() -> str:
    """Returns the current date and time as an ISO-8601 string."""
    return datetime.now().isoformat()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main() -> None:
    """Run the MCP server with SSE transport."""
    print("[SENSEI] MCP Server starting on SSE transport...")
    mcp.run(transport="sse")


if __name__ == "__main__":
    main()
