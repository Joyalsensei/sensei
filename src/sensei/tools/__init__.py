"""Tool registry — imports and registers all tool modules with the MCP server.

Add new tool modules here as you build them — exactly like FRIDAY's pattern::

    from sensei.tools import my_new_module

    def register_all_tools(mcp):
        ...
        my_new_module.register(mcp)
"""

from sensei.tools import (
    web,
    weather,
    finance,
    system,
    utils,
    desktop,
    productivity,
    reminders,
    memory,
    session,
)


def register_all_tools(mcp):
    """Register all tool modules onto the MCP server instance."""
    web.register(mcp)
    weather.register(mcp)
    finance.register(mcp)
    system.register(mcp)
    utils.register(mcp)
    desktop.register(mcp)
    productivity.register(mcp)
    reminders.register(mcp)
    memory.register(mcp)
    session.register(mcp)
