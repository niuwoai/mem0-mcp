"""Mem0 gateway & Web management UI behind SSLcat authentication."""

from __future__ import annotations

import hmac
import http.client
import json
import logging
import os
from pathlib import Path
import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

VERSION = "0.3.0-rc1"
LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = 18765
UPSTREAM_HOST = "127.0.0.1"
UPSTREAM_PORT = 8765
TOKEN_FILE = Path("/opt/mem0-public-gateway/secret/token")
WEB_UI_FILE = Path("/opt/mem0-public-gateway/web_ui.html")
MARKED_JS_FILE = Path("/opt/mem0-public-gateway/vendor/marked.min.js")
MAX_REQUEST_BYTES = 1_048_576
MAX_RESPONSE_BYTES = 4_194_304
UPSTREAM_TIMEOUT_SECONDS = 660
MAX_CONCURRENT_REQUESTS = 8
MAX_CONNECTIONS = 32
CLIENT_IO_TIMEOUT_SECONDS = 15
ALLOWED_HOSTS = {"mem0.83d.me", "127.0.0.1", "localhost"}


def load_or_create_token() -> str:
    TOKEN_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not TOKEN_FILE.exists():
        token = secrets.token_urlsafe(48)
        try:
            fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "w", encoding="ascii") as output:
                output.write(token + "\n")
    info = TOKEN_FILE.stat()
    if info.st_mode & 0o077:
        raise PermissionError("gateway token has permissions wider than 0600")
    token = TOKEN_FILE.read_text(encoding="ascii").strip()
    if len(token) < 48:
        raise ValueError("gateway token is too short")
    return token


def _parse_mcp_body(raw: bytes, content_type: str) -> dict:
    if "text/event-stream" in content_type.lower():
        for line in raw.decode("utf-8", errors="replace").splitlines():
            if line.startswith("data:"):
                chunk = line[5:].strip()
                if chunk:
                    return json.loads(chunk)
        raise RuntimeError("empty event-stream from upstream MCP")
    return json.loads(raw.decode("utf-8"))


def _mcp_post(payload: dict, session_id: str | None = None) -> tuple[int, str | None, dict]:
    headers = {
        "Host": f"{UPSTREAM_HOST}:{UPSTREAM_PORT}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    conn = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=UPSTREAM_TIMEOUT_SECONDS)
    try:
        conn.request("POST", "/mcp", body=json.dumps(payload).encode("utf-8"), headers=headers)
        resp = conn.getresponse()
        raw = resp.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise RuntimeError("upstream response too large")
        ctype = resp.getheader("Content-Type") or ""
        return resp.status, resp.getheader("Mcp-Session-Id"), _parse_mcp_body(raw, ctype)
    finally:
        conn.close()


def call_mcp_tool(tool_name: str, arguments: dict) -> tuple[bool, dict | str]:
    status, session_id, init_res = _mcp_post({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "mem0-web-ui", "version": VERSION},
        },
    })
    if status != 200 or "result" not in init_res:
        return False, "MCP 初始化失败"

    status, _, res = _mcp_post(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        },
        session_id=session_id,
    )
    if status != 200 or "result" not in res:
        err = res.get("error", {}).get("message") if isinstance(res, dict) else None
        return False, err or "MCP 工具调用失败"
    result = res["result"]
    if result.get("isError"):
        msg = "操作失败"
        content = result.get("content")
        if isinstance(content, list) and content and isinstance(content[0], dict):
            msg = str(content[0].get("text") or msg)
        return False, msg
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return True, structured
    content = result.get("content")
    if isinstance(content, list) and content and isinstance(content[0], dict):
        return True, json.loads(content[0].get("text", "{}"))
    return True, {}


def fetch_upstream_health() -> tuple[int, bytes]:
    conn = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=15)
    try:
        conn.request("GET", "/health", headers={"Host": f"{UPSTREAM_HOST}:{UPSTREAM_PORT}"})
        resp = conn.getresponse()
        return resp.status, resp.read(65536)
    finally:
        conn.close()


class Gateway(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], token: str, html_bytes: bytes, marked_bytes: bytes = b"") -> None:
        super().__init__(address, Handler)
        self.token = token
        self.html_bytes = html_bytes
        self.marked_bytes = marked_bytes
        self.capacity = threading.BoundedSemaphore(MAX_CONCURRENT_REQUESTS)
        self.connections = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def process_request(self, request: socket.socket, client_address: tuple[str, int]) -> None:
        if not self.connections.acquire(blocking=False):
            request.close()
            return
        request.settimeout(CLIENT_IO_TIMEOUT_SECONDS)
        try:
            super().process_request(request, client_address)
        except Exception:
            self.connections.release()
            raise

    def process_request_thread(self, request: socket.socket, client_address: tuple[str, int]) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()


class Handler(BaseHTTPRequestHandler):
    server: Gateway
    server_version = "Mem0Gateway/" + VERSION
    sys_version = ""

    def log_message(self, format: str, *args: object) -> None:
        logging.info("request completed status=%s", args[1] if len(args) > 1 else "unknown")

    def reply(self, status: int, payload: bytes = b"", content_type: str = "text/plain; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("X-App-Version", VERSION)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def reply_json(self, status: int, data: object) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.reply(status, body, "application/json; charset=utf-8")

    def check_host(self) -> bool:
        host = self.headers.get("Host", "").split(":", 1)[0].lower()
        if host not in ALLOWED_HOSTS:
            self.reply(421)
            return False
        return True

    def authorized_bearer(self) -> bool:
        header = self.headers.get("Authorization", "")
        if len(header) > 256 or not header.startswith("Bearer "):
            return False
        return hmac.compare_digest(header[7:], self.server.token)

    def read_body(self) -> bytes | None:
        if self.headers.get("Expect", "").lower() == "100-continue":
            self.reply(417)
            return None
        raw_length = self.headers.get("Content-Length", "")
        if not raw_length.isdecimal():
            self.reply(411)
            return None
        length = int(raw_length)
        if length > MAX_REQUEST_BYTES:
            self.reply(413)
            return None
        try:
            body = self.rfile.read(length)
        except (TimeoutError, OSError):
            self.reply(408)
            return None
        if len(body) != length:
            self.reply(400)
            return None
        return body

    def _run_with_capacity(self, fn) -> None:
        if not self.server.capacity.acquire(blocking=False):
            self.reply_json(429, {"error": "请求过于频繁，请稍后重试"})
            return
        try:
            fn()
        except Exception:
            logging.exception("request failed")
            self.reply_json(502, {"error": "上游 Mem0 服务暂不可用"})
        finally:
            self.server.capacity.release()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/health":
            self.reply(200)
            return
        if not self.check_host():
            return
        if path in ("/", "/index.html"):
            self.reply(200, self.server.html_bytes, "text/html; charset=utf-8")
            return
        if path == "/vendor/marked.min.js" and self.server.marked_bytes:
            self.reply(200, self.server.marked_bytes, "application/javascript; charset=utf-8")
            return
        if path == "/api/status":
            def _handle():
                status, body = fetch_upstream_health()
                self.reply(status, body, "application/json; charset=utf-8")
            self._run_with_capacity(_handle)
            return
        if path == "/api/mcp-info":
            host = self.headers.get("Host", "mem0.83d.me").split(":", 1)[0] or "mem0.83d.me"
            scheme = "https" if host == "mem0.83d.me" else "http"
            self.reply_json(200, {
                "endpoint": f"{scheme}://{host}/mcp",
                "transport": "streamable-http",
                "auth_type": "bearer",
                "api_key": self.server.token,
            })
            return
        if path == "/api/memories":
            qs = parse_qs(parsed.query)
            namespace = (qs.get("namespace") or ["personal"])[0]
            try:
                limit = int((qs.get("limit") or ["100"])[0])
            except ValueError:
                self.reply_json(400, {"error": "无效的 limit 参数"})
                return
            limit = max(1, min(limit, 100))

            def _handle():
                ok, res = call_mcp_tool("list_memories", {"namespace": namespace, "limit": limit})
                if ok:
                    self.reply_json(200, res)
                else:
                    self.reply_json(400, {"error": res})
            self._run_with_capacity(_handle)
            return
        if path == "/mcp":
            if not self.authorized_bearer():
                self.reply(401)
                return
            self.reply(405)
            return
        self.reply(404)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if not self.check_host():
            return
        if path == "/mcp":
            if not self.authorized_bearer():
                self.reply(401)
                return
            body = self.read_body()
            if body is None:
                return
            self._run_with_capacity(lambda: self.forward_mcp(body))
            return
        if path in ("/api/memories", "/api/search"):
            body = self.read_body()
            if body is None:
                return
            try:
                data = json.loads(body.decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("JSON body must be an object")
            except Exception:
                self.reply_json(400, {"error": "无效的 JSON 请求体"})
                return

            if path == "/api/memories":
                namespace = str(data.get("namespace") or "personal")
                text = str(data.get("text") or "")
                infer = bool(data.get("infer", True))

                def _handle():
                    ok, res = call_mcp_tool("add_memory", {"namespace": namespace, "text": text, "infer": infer})
                    if ok:
                        self.reply_json(200, res)
                    else:
                        self.reply_json(400, {"error": res})
                self._run_with_capacity(_handle)
                return

            if path == "/api/search":
                namespace = str(data.get("namespace") or "personal")
                query = str(data.get("query") or "")
                try:
                    limit = max(1, min(int(data.get("limit", 20)), 100))
                except (TypeError, ValueError):
                    self.reply_json(400, {"error": "无效的 limit 参数"})
                    return

                def _handle():
                    ok, res = call_mcp_tool("search_memories", {"namespace": namespace, "query": query, "limit": limit})
                    if ok:
                        self.reply_json(200, res)
                    else:
                        self.reply_json(400, {"error": res})
                self._run_with_capacity(_handle)
                return
        self.reply(404)

    def do_PUT(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if not self.check_host():
            return
        if path.startswith("/api/memories/"):
            memory_id = path[len("/api/memories/"):].strip("/")
            body = self.read_body()
            if body is None:
                return
            try:
                data = json.loads(body.decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("JSON body must be an object")
            except Exception:
                self.reply_json(400, {"error": "无效的 JSON 请求体"})
                return
            namespace = str(data.get("namespace") or "personal")
            text = str(data.get("text") or "")

            def _handle():
                ok, res = call_mcp_tool("update_memory", {"namespace": namespace, "memory_id": memory_id, "text": text})
                if ok:
                    self.reply_json(200, res)
                else:
                    self.reply_json(400, {"error": res})
            self._run_with_capacity(_handle)
            return
        self.reply(404)

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if not self.check_host():
            return
        if path == "/mcp":
            if not self.authorized_bearer():
                self.reply(401)
                return
            self._run_with_capacity(lambda: self.forward_mcp(None))
            return
        if path.startswith("/api/memories/"):
            memory_id = path[len("/api/memories/"):].strip("/")
            qs = parse_qs(parsed.query)
            namespace = (qs.get("namespace") or ["personal"])[0]

            def _handle():
                ok, res = call_mcp_tool("delete_memory", {"namespace": namespace, "memory_id": memory_id})
                if ok:
                    self.reply_json(200, res)
                else:
                    self.reply_json(400, {"error": res})
            self._run_with_capacity(_handle)
            return
        self.reply(404)

    def forward_mcp(self, body: bytes | None) -> None:
        headers = {"Host": f"{UPSTREAM_HOST}:{UPSTREAM_PORT}"}
        for name in ("Accept", "Content-Type", "Mcp-Session-Id", "MCP-Protocol-Version"):
            if value := self.headers.get(name):
                headers[name] = value
        conn = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=UPSTREAM_TIMEOUT_SECONDS)
        try:
            conn.request(self.command, "/mcp", body=body, headers=headers)
            response = conn.getresponse()
            if response.getheader("Content-Type", "").lower().startswith("text/event-stream"):
                logging.error("unsupported upstream streaming response")
                self.reply(502)
                return
            payload = response.read(MAX_RESPONSE_BYTES + 1)
            if len(payload) > MAX_RESPONSE_BYTES:
                self.reply(502)
                return
            self.send_response(response.status)
            for name in ("Content-Type", "Mcp-Session-Id", "X-MCP-Protocol-Version"):
                if value := response.getheader(name):
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if payload:
                self.wfile.write(payload)
        except (OSError, http.client.HTTPException):
            logging.exception("MCP upstream unavailable")
            self.reply(502)
        finally:
            conn.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    html_bytes = WEB_UI_FILE.read_bytes()
    marked_bytes = MARKED_JS_FILE.read_bytes() if MARKED_JS_FILE.is_file() else b""
    with Gateway((LISTEN_HOST, LISTEN_PORT), load_or_create_token(), html_bytes, marked_bytes) as gateway:
        logging.info("gateway + web UI ready on loopback port %d", LISTEN_PORT)
        gateway.serve_forever()
