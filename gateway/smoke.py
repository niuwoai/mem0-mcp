"""Read-only MCP initialization and tool-discovery smoke test; never prints credentials."""

import json
import os
import pathlib
import subprocess
import sys
import urllib.request

TOKEN_PATH = pathlib.Path("/opt/mem0-public-gateway/secret/token")
REMOTE = os.getenv("MEM0_SMOKE_SSH_HOST", "").strip()


def load_token():
    if TOKEN_PATH.exists():
        return TOKEN_PATH.read_text(encoding="ascii").strip()
    if not REMOTE or REMOTE.startswith("-") or any(c.isspace() for c in REMOTE):
        raise ValueError("Set MEM0_SMOKE_SSH_HOST to a trusted SSH destination")
    process = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", REMOTE,
         "python3 -I -c 'from pathlib import Path; import sys; sys.stdout.write(Path(\"/opt/mem0-public-gateway/secret/token\").read_text().strip())'"],
        check=True, capture_output=True, text=True, timeout=15,
    )
    return process.stdout


def call(url, token, method, ident, session=None):
    payload = {"jsonrpc": "2.0", "id": ident, "method": method,
               "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                          "clientInfo": {"name": "gateway-smoke", "version": "1"}} if method == "initialize" else {}}
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json",
               "Accept": "application/json, text/event-stream", "Host": "mem0.83d.me"}
    if session:
        headers["Mcp-Session-Id"] = session
    request = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.load(response)
        return response.status, response.headers.get("Mcp-Session-Id"), result


def main():
    url = sys.argv[1]
    token = load_token()
    status, session, initialized = call(url, token, "initialize", 1)
    if status != 200 or "result" not in initialized:
        raise RuntimeError("MCP initialization failed")
    status, _, tools = call(url, token, "tools/list", 2, session)
    names = {item["name"] for item in tools.get("result", {}).get("tools", [])}
    expected = {"add_memory", "search_memories", "list_memories", "get_memory", "update_memory", "delete_memory"}
    if status != 200 or not expected.issubset(names):
        raise RuntimeError("MCP tool discovery failed")
    print(f"authorized-mcp-ok status={status} tools={len(names)}")


if __name__ == "__main__":
    main()
