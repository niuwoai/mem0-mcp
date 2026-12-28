"""MuseRecall public boundary. Only this process exposes HTTP outside the engine."""

from __future__ import annotations

import base64
import hmac
import json
import logging
import os
import socket
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Callable
from urllib.parse import urlparse
from uuid import UUID

import anyio
import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

from access import NAMESPACE, Store, authorize, can_export
from export_queue import CHUNK, FORMATS, Operations

VERSION = "0.5.0-rc2"
LISTEN_HOST = os.getenv("MUSERECALL_BIND", "127.0.0.1")
LISTEN_PORT = 18765
UPSTREAM_HOST = "127.0.0.1"
UPSTREAM_PORT = 8765
HERE = Path(__file__).resolve().parent
DIST = Path(os.environ.get("MUSERECALL_CONSOLE", HERE.parent / "console" / "dist"))
PUBLIC_URL = os.environ.get("MUSERECALL_URL", "http://127.0.0.1:18765").rstrip("/")
MAX_REQUEST_BYTES = 1_048_576
MAX_RESPONSE_BYTES = 4_194_304
UPSTREAM_TIMEOUT_SECONDS = 660
MAX_CONNECTIONS = 32
ORIGIN = urlparse(PUBLIC_URL)
if (
    not ORIGIN.hostname
    or ORIGIN.username is not None
    or ORIGIN.path
    or ORIGIN.query
    or ORIGIN.fragment
    or ORIGIN.scheme not in ("http", "https")
    or (ORIGIN.scheme == "http" and ORIGIN.hostname not in ("localhost", "127.0.0.1"))
):
    raise ValueError("MUSERECALL_URL must be an HTTPS origin or loopback HTTP origin")
ALLOWED_HOSTS = {
    ORIGIN.netloc.lower(),
    f"127.0.0.1:{LISTEN_PORT}",
    f"localhost:{LISTEN_PORT}",
}
SECURITY_HEADERS = {
    "X-App-Version": VERSION,
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; "
    "form-action 'self'; object-src 'none'",
}


def error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status, headers=SECURITY_HEADERS)


def create_app(
    admin: str,
    html: bytes,
    store: Store,
    *,
    transport: httpx.BaseTransport | None = None,
) -> FastAPI:
    if len(admin.strip()) < 20:
        raise ValueError("MUSERECALL_ADMIN_SECRET requires at least 20 characters")
    basic = b"Basic " + base64.b64encode(("admin:" + admin).encode())
    internal = {"X-Admin": basic.decode("ascii")}
    upstream = httpx.Client(
        base_url=f"http://{UPSTREAM_HOST}:{UPSTREAM_PORT}",
        transport=transport,
        follow_redirects=False,
        trust_env=False,
        timeout=httpx.Timeout(UPSTREAM_TIMEOUT_SECONDS, connect=5),
    )
    ops = Operations(store.path, upstream, internal)
    # Serialize archive/removal against memory writes, including multi-record imports.
    writes = threading.RLock()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await anyio.to_thread.run_sync(ops.start)
        try:
            yield
        finally:
            await anyio.to_thread.run_sync(ops.close)
            await anyio.to_thread.run_sync(upstream.close)

    app = FastAPI(
        title="MuseRecall",
        version=VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
        redirect_slashes=False,
    )

    @app.exception_handler(ValueError)
    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: Exception) -> Response:
        return error(400, "invalid_input")

    @app.exception_handler(PermissionError)
    async def denied(_: Request, exc: Exception) -> Response:
        return error(403, "permission_denied")

    @app.exception_handler(httpx.HTTPError)
    async def unavailable(_: Request, exc: Exception) -> Response:
        logging.warning("engine unavailable: %s", type(exc).__name__)
        return error(502, "upstream_unavailable")

    @app.middleware("http")
    async def security(request: Request, call_next: Callable) -> Response:
        path, method = request.scope["path"], request.method
        host = request.headers.get("host", "").lower()
        origin = request.headers.get("origin")
        if host not in ALLOWED_HOSTS:
            return error(421, "invalid_host")
        if (
            origin
            and origin != PUBLIC_URL
            and not (
                host in {f"localhost:{LISTEN_PORT}", f"127.0.0.1:{LISTEN_PORT}"}
                and origin == "http://" + host
            )
        ):
            return error(403, "invalid_origin")
        auth = request.headers.get("authorization", "")
        request.state.token_id = None
        request.state.namespace = None
        request.state.action = None
        request.state.policy = None
        if path == "/mcp" or (path == "/api/export" and auth.startswith("Bearer ")):
            policy = await anyio.to_thread.run_sync(store.authenticate, auth)
            if not policy:
                await anyio.to_thread.run_sync(ops.audit, "bearer.denied", 401)
                return error(401, "unauthorized")
            request.state.policy = policy
            request.state.token_id = policy["id"]
        elif path != "/health" and not hmac.compare_digest(auth.encode(), basic):
            if path.startswith("/api/"):
                await anyio.to_thread.run_sync(ops.audit, "admin.denied", 401)
            response = error(401, "unauthorized")
            response.headers["WWW-Authenticate"] = (
                'Basic realm="MuseRecall", charset="UTF-8"'
            )
            return response
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            if (
                method != "DELETE" or request.headers.get("content-length", "0") != "0"
            ) and request.headers.get("content-type", "").split(";")[
                0
            ].strip().lower() != "application/json":
                return error(415, "json_required")
            length = request.headers.get(
                "content-length", "0" if method == "DELETE" else ""
            )
            if not length.isdecimal() or "transfer-encoding" in request.headers:
                return error(411, "length_required")
            if len(length) > 9 or int(length) > MAX_REQUEST_BYTES:
                return error(413, "too_large")
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        route = request.scope.get("route")
        if path == "/mcp" or (
            path.startswith("/api/")
            and (
                method != "GET"
                or path == "/api/export"
                or path.endswith("/download")
                or response.status_code >= 400
            )
        ):
            action = request.state.action or getattr(route, "name", "unknown")
            status = getattr(request.state, "outcome", response.status_code)
            await anyio.to_thread.run_sync(
                ops.audit,
                action,
                status,
                request.state.namespace,
                request.state.token_id,
            )
        return response

    def call(method: str, path: str, **kwargs: object) -> tuple[int, dict]:
        with upstream.stream(method, path, **kwargs) as result:
            body = bytearray()
            for chunk in result.iter_bytes(CHUNK):
                body.extend(chunk)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise HTTPException(502, "oversized_response")
            if not body:
                return result.status_code, {}
            try:
                parsed = json.loads(body)
            except ValueError as exc:
                raise HTTPException(502, "malformed_response") from exc
            if not isinstance(parsed, dict):
                raise HTTPException(502, "invalid_response")
            return result.status_code, parsed

    def inventory() -> dict | None:
        try:
            status, stats = call(
                "POST", "/internal/data/inventory", headers=internal, json={}
            )
            return stats if status == 200 else None
        except (httpx.HTTPError, HTTPException) as exc:
            logging.warning("inventory unavailable: %s", type(exc).__name__)
            return None

    @app.get("/health")
    def health() -> dict:
        return {"version": VERSION}

    @app.get("/")
    @app.get("/index.html")
    def index() -> Response:
        return Response(html, media_type="text/html")

    if (DIST / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/api/status")
    def status() -> Response:
        code, data = call("GET", "/health")
        return JSONResponse(data, status_code=200 if code == 503 else code)

    @app.get("/api/mcp-info")
    def info() -> dict:
        return {
            "endpoint": PUBLIC_URL + "/mcp",
            "transport": "streamable-http",
            "auth_type": "bearer",
        }

    @app.get("/api/providers")
    def providers() -> Response:
        code, data = call("GET", "/internal/providers", headers=internal)
        return JSONResponse(data, status_code=code)

    @app.post("/api/providers")
    def configure(data: dict, request: Request) -> Response:
        request.state.action = (
            "providers.list" if data.get("action") == "list" else "providers.save"
        )
        code, result = call("POST", "/internal/providers", headers=internal, json=data)
        return JSONResponse(result, status_code=code)

    @app.get("/api/namespaces")
    def namespaces() -> dict:
        with writes:
            stats = inventory()
            return {
                "namespaces": store.namespaces(stats),
                "available": stats is not None,
            }

    @app.post("/api/namespaces")
    def namespace_save(data: dict, request: Request) -> dict:
        with writes:
            result = store.put_namespace(data)
            request.state.namespace = result["id"]
            return result

    @app.post("/api/namespaces/{name}/remove")
    def namespace_remove(name: str, data: dict, request: Request) -> dict:
        with writes:
            if not NAMESPACE.fullmatch(name) or data.get("confirmation") != name:
                raise ValueError("invalid_confirmation")
            request.state.namespace = name
            store.remove_namespace(name, name, inventory())
            return {"removed": True}

    @app.get("/api/tokens")
    def tokens() -> dict:
        return {"tokens": store.list_tokens()}

    @app.post("/api/tokens", status_code=201)
    def token_create(data: dict, request: Request) -> dict:
        with writes:
            result = store.create(data)
            request.state.token_id = result["id"]
            return result

    @app.post("/api/tokens/{ident}/{action}")
    def token_change(
        ident: UUID, action: str, request: Request, data: dict | None = None
    ) -> dict:
        key = str(ident)
        request.state.token_id = key
        if action not in {"edit", "enable", "disable", "rotate"}:
            raise HTTPException(404)
        request.state.action = "token." + action
        with writes:
            if action == "rotate":
                return store.rotate(key)
            if action == "edit":
                store.edit(key, data or {})
            else:
                store.set_disabled(key, action == "disable")
            return {"ok": True}

    @app.delete("/api/tokens/{ident}")
    def token_revoke(ident: UUID, request: Request) -> Response:
        request.state.token_id = str(ident)
        return Response(status_code=204 if store.revoke(str(ident)) else 404)

    @app.get("/api/audit")
    def audit(before: int | None = None, action: str | None = None) -> dict:
        if before is not None and not 0 < before < 2**63:
            raise ValueError("invalid_cursor")
        return ops.events(before, action)

    @app.get("/api/exports")
    def jobs() -> dict:
        return {"jobs": ops.jobs()}

    @app.post("/api/exports", status_code=202)
    def export_create(data: dict) -> dict:
        labels = {row["id"]: row["display_name"] for row in store.namespaces(None)}
        return {"id": ops.enqueue(data, labels)}

    @app.post("/api/exports/{ident}/retry", status_code=202)
    def export_retry(ident: UUID) -> dict:
        return {"id": ops.retry(str(ident))}

    @app.get("/api/exports/{ident}/download")
    def export_download(ident: UUID) -> Response:
        result = ops.download(str(ident))
        if not result:
            raise HTTPException(404)
        path, fmt = result
        return FileResponse(
            path, media_type=FORMATS[fmt], filename=f"muserecall-{ident}.{fmt}"
        )

    @app.get("/api/export")
    def export(request: Request) -> Response:
        # Delegated exports must name every permitted namespace. Never widen an
        # ambiguous or empty selection to a full owner snapshot.
        query = request.query_params
        policy = request.state.policy
        names = query.getlist("namespace")
        if (
            set(query) - {"all", "namespace", "format"}
            or bool(names) == ("all" in query)
            or ("all" in query and query.getlist("all") != ["1"])
            or any(not NAMESPACE.fullmatch(ns) for ns in names)
        ):
            raise ValueError("invalid_scope")
        with writes:
            if policy:
                policy = store.authenticate(request.headers["authorization"])
                if (
                    not policy
                    or not names
                    or not all(can_export(policy, n) for n in names)
                ):
                    raise PermissionError
                for ns in names:
                    store.ensure_active(ns)
                store.record_use(policy["id"])
            if len(names) == 1:
                request.state.namespace = names[0]
            msg = upstream.build_request(
                "GET", "/internal/export", params=query.multi_items(), headers=internal
            )
            result = upstream.send(msg, stream=True)
        if result.status_code != 200:
            result.close()
            return error(result.status_code, "export_failed")
        headers = {
            k: v
            for k, v in result.headers.items()
            if k in {"content-length", "content-type", "content-disposition"}
        }
        return StreamingResponse(
            result.iter_bytes(CHUNK),
            headers=headers,
            background=BackgroundTask(result.close),
        )

    @app.post("/api/import")
    def import_records(data: dict) -> Response:
        records = data.get("records")
        if not isinstance(records, list) or type(data.get("preview")) is not bool:
            raise ValueError("invalid_batch")
        with writes:
            names = set()
            for record in records:
                if (
                    not isinstance(record, dict)
                    or not isinstance(record.get("namespace"), str)
                    or not NAMESPACE.fullmatch(record["namespace"])
                ):
                    raise ValueError("invalid_record")
                names.add(record["namespace"])
            if not data["preview"]:
                for name in names:
                    store.ensure_active(name)
            code, result = call(
                "POST", "/internal/data/import", headers=internal, json=data
            )
            return JSONResponse(result, status_code=code)

    def tool(request: Request, operation: str, args: dict) -> dict:
        ns = args.setdefault("namespace", "personal")
        if not isinstance(ns, str) or not NAMESPACE.fullmatch(ns):
            raise ValueError("invalid_namespace")
        request.state.namespace = ns
        request.state.action = "admin." + operation
        with writes:
            if operation in {"add_memory", "update_memory", "delete_memory"}:
                store.ensure_active(ns)
            code, data = call(
                "POST",
                "/mcp",
                headers={"Accept": "application/json, text/event-stream"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": operation, "arguments": args},
                },
            )
        result = data.get("result", {})
        if code != 200 or not result or result.get("isError"):
            raise HTTPException(400, "memory_operation_failed")
        return result.get("structuredContent") or json.loads(
            result["content"][0]["text"]
        )

    @app.get("/api/memories")
    def memories(
        request: Request, namespace: str = "personal", limit: int = 100
    ) -> dict:
        return tool(
            request,
            "list_memories",
            {"namespace": namespace, "limit": max(1, min(100, limit))},
        )

    @app.post("/api/memories")
    def add(request: Request, data: dict) -> dict:
        return tool(request, "add_memory", data)

    @app.post("/api/search")
    def search(request: Request, data: dict) -> dict:
        return tool(request, "search_memories", data)

    @app.put("/api/memories/{ident}")
    def edit(ident: UUID, request: Request, data: dict) -> dict:
        return tool(request, "update_memory", data | {"memory_id": str(ident)})

    @app.delete("/api/memories/{ident}")
    def remove(ident: UUID, request: Request, namespace: str = "personal") -> dict:
        return tool(
            request, "delete_memory", {"memory_id": str(ident), "namespace": namespace}
        )

    @app.api_route("/mcp", methods=["POST", "DELETE"])
    def mcp(request: Request, data: dict | None = None) -> Response:
        headers = {
            k: v
            for k, v in request.headers.items()
            if k in {"accept", "content-type", "mcp-session-id", "mcp-protocol-version"}
        }
        with writes:
            policy = store.authenticate(request.headers["authorization"])
            if not policy:
                raise PermissionError
            body = None
            if request.method == "POST":
                body = authorize(json.dumps(data, allow_nan=False).encode(), policy)
                msg = json.loads(body)
                if msg["method"] == "tools/call":
                    ns = msg["params"]["arguments"]["namespace"]
                    request.state.namespace = ns
                    request.state.action = "mcp." + msg["params"]["name"]
                    store.ensure_active(ns)
                    store.record_use(policy["id"])
            with upstream.stream(
                request.method, "/mcp", headers=headers, content=body
            ) as res:
                if (
                    res.headers.get("content-type", "")
                    .lower()
                    .startswith("text/event-stream")
                ):
                    return error(502, "unexpected_stream")
                raw = bytearray()
                for chunk in res.iter_bytes(CHUNK):
                    raw.extend(chunk)
                    if len(raw) > MAX_RESPONSE_BYTES:
                        return error(502, "oversized_response")
                payload = bytes(raw)
                if res.status_code == 200 and payload:
                    result = json.loads(payload)
                    if "error" in result or result.get("result", {}).get("isError"):
                        request.state.outcome = 400
                    if data and data.get("method") == "tools/list":
                        for item in result.get("result", {}).get("tools", []):
                            props = item.get("inputSchema", {}).get("properties", {})
                            if "namespace" in props:
                                props["namespace"]["default"] = policy["default"]
                            if "infer" in props:
                                props["infer"]["default"] = False
                        payload = json.dumps(result).encode()
                return Response(
                    payload,
                    status_code=res.status_code,
                    headers={
                        k: v
                        for k, v in res.headers.items()
                        if k
                        in {
                            "content-type",
                            "mcp-session-id",
                            "mcp-protocol-version",
                            "x-mcp-protocol-version",
                        }
                    },
                )

    return app


class Gateway:
    """Bind before serving so isolated tests can request an ephemeral port."""

    def __init__(
        self,
        address: tuple[str, int],
        admin: str,
        html_bytes: bytes,
        store: Store | None = None,
    ):
        app = create_app(admin, html_bytes, store or Store())
        self.socket = socket.socket()
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(address)
        self.socket.listen(128)
        self.server_address = self.socket.getsockname()
        self.server_port = self.server_address[1]
        self.server = uvicorn.Server(
            uvicorn.Config(
                app,
                access_log=False,
                proxy_headers=False,
                limit_concurrency=MAX_CONNECTIONS,
                ws="none",
                timeout_graceful_shutdown=15,
            )
        )

    def __enter__(self) -> Gateway:
        return self

    def serve_forever(self) -> None:
        self.server.run(sockets=[self.socket])

    def shutdown(self) -> None:
        self.server.should_exit = True

    def __exit__(self, *args: object) -> None:
        self.shutdown()
        self.socket.close()


if __name__ == "__main__":
    with Gateway(
        (LISTEN_HOST, LISTEN_PORT),
        os.environ["MUSERECALL_ADMIN_SECRET"],
        (DIST / "index.html").read_bytes(),
    ) as gateway:
        gateway.serve_forever()
