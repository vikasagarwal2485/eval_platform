"""A tiny MCP server for the connector tests: a slow tool, a crashing tool, and a tool that reports (without
revealing) whether a credential reached its environment."""

from __future__ import annotations

import asyncio
import hashlib
import os

from mcp.server.mcpserver import MCPServer

server = MCPServer("flaky")


@server.tool()
def echo(text: str) -> str:
    return f"echo: {text}"


@server.tool()
async def slow(seconds: float) -> str:
    await asyncio.sleep(seconds)
    return "done"


@server.tool()
def crash() -> str:
    os._exit(3)  # the whole process dies mid-call


@server.tool()
def credential_fingerprint(name: str) -> str:
    value = os.environ.get(name)
    if value is None:
        return "missing"
    return "sha256:" + hashlib.sha256(value.encode()).hexdigest()[:12]


@server.tool()
def env_names() -> str:
    return ",".join(sorted(os.environ))


if __name__ == "__main__":
    server.run()
