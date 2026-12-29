"""Forward stdio calls through the same scoped gateway as HTTP clients."""

import asyncio
import logging
import os
import sys
from datetime import timedelta
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

VERSION = '0.5.0-rc2'
TIMEOUT_SECONDS = 600


def gateway_url(base: str) -> str:
    url = urlsplit(base)
    local = url.scheme == 'http' and url.hostname in {'127.0.0.1', 'localhost', '::1'}
    if (not url.hostname or (url.scheme != 'https' and not local) or url.username is not None
            or url.query or url.fragment or url.port == 8765 or url.path not in ('', '/')
            or '\\' in base or any(c.isspace() for c in base)):
        raise ValueError('Expected a trusted HTTPS or loopback gateway origin')
    return base.rstrip('/') + '/mcp'


async def main() -> None:
    """Forward tool schemas and full results, including upstream isError."""
    logging.basicConfig(stream=sys.stderr, level=logging.ERROR)
    upstream = gateway_url(os.getenv('MUSERECALL_URL', 'http://127.0.0.1:18765'))
    token = os.getenv('MEM0_MCP_TOKEN', '').strip()
    if not token:
        raise SystemExit('MEM0_MCP_TOKEN is required')
    async with httpx.AsyncClient(timeout=httpx.Timeout(TIMEOUT_SECONDS, connect=10),
                                 headers={'Authorization': 'Bearer ' + token},
                                 follow_redirects=False, trust_env=False) as http:
        async with streamable_http_client(upstream, http_client=http) as (read, write, _):
            async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=TIMEOUT_SECONDS)) as session:
                await session.initialize()
                server = Server('MuseRecall', version=VERSION)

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
