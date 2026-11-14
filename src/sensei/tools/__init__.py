"""Tool registry — imports and registers all tool modules with the MCP server.

Add new tool modules here as you build them — exactly like FRIDAY's pattern::

    from sensei.tools import my_new_module

    def register_all_tools(mcp):
        ...
        my_new_module.register(mcp)
"""

from sensei.tools import (
    breadth,
    calendar,
    desktop,
    finance,
    memory,
    productivity,
    reminders,
    scheduler,
    session,
    skills,
    system,
    utils,
    weather,
    web,
)


def register_all_tools(mcp):
    """Register all tool modules onto the MCP server instance."""
    breadth.register(mcp)
    calendar.register(mcp)
    desktop.register(mcp)
    finance.register(mcp)
    memory.register(mcp)
    productivity.register(mcp)
    reminders.register(mcp)
    scheduler.register(mcp)
    session.register(mcp)
    skills.register(mcp)
    system.register(mcp)
    utils.register(mcp)
    weather.register(mcp)
    web.register(mcp)
