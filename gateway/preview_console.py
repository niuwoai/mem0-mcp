"""Loopback-only UI fixture with synthetic data and no network access to a real engine."""

from __future__ import annotations

import base64
import json
import os
import secrets
import tempfile
from pathlib import Path

import httpx
import uvicorn

from access import Store


def preview_engine(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    data = json.loads(request.content or b"{}")
    if path == "/health":
        return httpx.Response(
            200,
            json={
                "ready": True,
                "app_version": "0.5.0-rc2",
                "llm": {"provider": "compatible", "model": "demo-chat"},
                "embedding": {
                    "provider": "compatible",
                    "model": "demo-embed",
                    "dimensions": 384,
                },
            },
        )
    if path == "/internal/data/inventory":
        return httpx.Response(
            200,
            json={
                "personal": {"count": 1, "updated_at": 1798416000},
                "work": {"count": 1, "updated_at": 1798416000},
            },
        )
    if path == "/internal/providers":
        if data.get("action") == "list":
            return httpx.Response(200, json={"models": ["demo-chat", "demo-embed"]})
        return httpx.Response(
            200,
            json={
                slot: {
                    "provider": "compatible",
                    "model": model,
                    "base": "https://example.org/v1",
                    "has_key": True,
                }
                for slot, model in [("chat", "demo-chat"), ("embedding", "demo-embed")]
            },
        )
    if path == "/mcp":
        ns = data["params"]["arguments"].get("namespace")
        item = {
            "id": "8f3bc80d-8e55-4b25-9546-bca70f160b58",
            "memory": "项目文档使用 Markdown 编写。"
            if ns == "work"
            else "喜欢在清晨阅读，周末去徒步。",
            "created_at": "2026-12-28T08:00:00Z",
            "updated_at": None,
        }
        return httpx.Response(
            200,
            json={
                "result": {"structuredContent": {"results": [item], "namespace": ns}}
            },
        )
    if path == "/internal/data/generate":
        return httpx.Response(200, content=b'{"memories":[]}')
    return httpx.Response(404)


def main() -> None:
    os.environ["MUSERECALL_URL"] = "http://127.0.0.1:18765"
    from gateway import DIST, create_app

    with tempfile.TemporaryDirectory(prefix="recall-demo-") as root:
        store = Store(Path(root))
        store.put_namespace(
            {
                "id": "personal",
                "display_name": "个人记忆",
                "note": "",
                "archived": False,
            }
        )
        store.put_namespace(
            {"id": "work", "display_name": "工作笔记", "note": "", "archived": False}
        )
        store.create(
            {
                "name": "Desktop",
                "default": "work",
                "scopes": {"work": "write", "personal": "read"},
            }
        )
        secret = secrets.token_urlsafe(32)
        app = create_app(
            secret,
            (DIST / "index.html").read_bytes(),
            store,
            transport=httpx.MockTransport(preview_engine),
        )

        @app.middleware("http")
        async def synthetic_login(request, call_next):
            request.scope["headers"] = [
                (k, v) for k, v in request.scope["headers"] if k != b"authorization"
            ]
            request.scope["headers"].append(
                (
                    b"authorization",
                    b"Basic " + base64.b64encode(("admin:" + secret).encode()),
                )
            )
            return await call_next(request)

        uvicorn.run(
            app, host="127.0.0.1", port=18765, access_log=False, proxy_headers=False
        )


if __name__ == "__main__":
    main()
