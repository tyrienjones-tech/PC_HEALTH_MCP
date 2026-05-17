"""CLI entry: `python -m mcp_server` starts the MCP server in stdio mode (the form Claude Desktop expects)."""

from mcp_server.server import mcp


if __name__ == "__main__":
    mcp.run()
