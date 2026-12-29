"""Verify tool discovery using an explicitly supplied MCP credential."""
import json
import os
import sys
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def main(url: str) -> None:
    dest = urlsplit(url)
    if dest.scheme != 'https' and not (dest.scheme == 'http' and dest.hostname in {'127.0.0.1', 'localhost'}):
        raise ValueError('Use HTTPS or loopback HTTP')
    token = os.environ['MEM0_MCP_TOKEN']
    headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json',
               'Accept': 'application/json, text/event-stream'}
    opener = build_opener(NoRedirect)
    for ident, method in enumerate(['initialize', 'tools/list'], start=1):
        params = {'protocolVersion': '2025-03-26', 'capabilities': {},
                  'clientInfo': {'name': 'muserecall-smoke', 'version': '1'}} if ident == 1 else {}
        raw = json.dumps({'jsonrpc': '2.0', 'id': ident, 'method': method, 'params': params}).encode()
        with opener.open(Request(url, data=raw, headers=headers), timeout=30) as response:
            result = json.load(response)['result']
    expected = {'add_memory', 'search_memories', 'list_memories', 'get_memory', 'update_memory', 'delete_memory'}
    if {tool['name'] for tool in result['tools']} != expected:
        raise RuntimeError('Unexpected tool list')
    print('MCP initialized; all six tools discovered')


if __name__ == '__main__':
    main(sys.argv[1])
