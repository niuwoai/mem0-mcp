"""Private SSH stdio transport for the single persistent Mem0 MCP engine."""

import asyncio
import logging
import sys
from datetime import timedelta

import httpx
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

VERSION = '0.1.0-rc3'
UPSTREAM = 'http://127.0.0.1:8765/mcp'
TIMEOUT_SECONDS = 600


async def main() -> None:
    """Forward tool schemas and full results, including upstream isError."""
    logging.basicConfig(stream=sys.stderr, level=logging.ERROR)
    async with httpx.AsyncClient(timeout=httpx.Timeout(TIMEOUT_SECONDS, connect=10), trust_env=False) as http:
        async with streamable_http_client(UPSTREAM, http_client=http) as (read, write, _):
            async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=TIMEOUT_SECONDS)) as session:
                await session.initialize()
                server = Server('private-mem0-ssh', version=VERSION)

                @server.list_tools()
                async def list_tools() -> list[types.Tool]:
                    return (await session.list_tools()).tools

                @server.call_tool()
                async def call_tool(name: str, arguments: dict[str, object]) -> types.CallToolResult:
                    return await session.call_tool(name, arguments, read_timeout_seconds=timedelta(seconds=TIMEOUT_SECONDS))

                async with stdio_server() as (stdin, stdout):
                    await server.run(stdin, stdout, server.create_initialization_options())


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except (OSError, httpx.HTTPError) as error:
        # Never print response bodies, prompts or memory content on stderr.
        print(f'Mem0 transport unavailable: {type(error).__name__}', file=sys.stderr)
        raise SystemExit(1) from None
