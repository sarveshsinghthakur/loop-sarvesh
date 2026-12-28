"""Minimal MCP server used by the test suite to verify real stdio transport."""
from __future__ import annotations

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("loop-test-server")


@mcp.tool()
def echo(text: str) -> str:
    """Echo the given text back."""
    return f"echo:{text}"


@mcp.tool()
def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


if __name__ == "__main__":
    mcp.run()
