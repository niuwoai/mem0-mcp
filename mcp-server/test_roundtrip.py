"""Isolated HTTP round trip: real gateway, FastMCP and embedded Mem0, synthetic provider."""

import json
import os
import secrets
import subprocess
import socket
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import uvicorn

import pytest

import reindex
import server


class Model(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        return

    def answer(self, data: dict) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def do_GET(self) -> None:
        assert self.path == "/v1/models"
        self.answer({"data": [{"id": "chat"}, {"id": "embed"}]})

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/v1/embeddings":
            self.answer(
                {
                    "object": "list",
                    "model": "embed",
                    "data": [
                        {
                            "object": "embedding",
                            "index": 0,
                            "embedding": [0.2, 0.3, 0.4],
                        }
                    ],
                }
            )
        else:
            assert self.path == "/v1/chat/completions"
            self.answer(
                {
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": '{"facts":[]}'},
                        }
                    ]
                }
            )


@contextmanager
def running(app):
    with app:
        thread = threading.Thread(target=app.serve_forever, daemon=True)
        thread.start()
        try:
            yield app.server_port
        finally:
            app.shutdown()
            thread.join(timeout=5)


@pytest.mark.parametrize("migration", [False, True], ids=["fresh", "reindex"])
def test_fresh_install(tmp_path, monkeypatch, migration):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "gateway"))
    import gateway
    from access import Store

    admin = secrets.token_hex(24)
    monkeypatch.setenv("MUSERECALL_ADMIN_SECRET", admin)
    monkeypatch.delenv("MUSERECALL_PROVIDER_KEY", raising=False)
    monkeypatch.setenv("MEM0_DIR", str(tmp_path / "memory/store"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    for attr, path in [
        ("PROVIDER_FILE", "memory/providers.json"),
        ("DATA_DIR", "memory/store"),
        ("QDRANT_PATH", "memory/store/qdrant"),
        ("HISTORY_PATH", "memory/store/history.db"),
    ]:
        monkeypatch.setattr(server, attr, tmp_path / path)
    service = server.MemoryService()
    with (
        socket.socket() as sock,
        running(ThreadingHTTPServer(("127.0.0.1", 0), Model)) as mp,
    ):
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        monkeypatch.setattr(gateway, "UPSTREAM_PORT", port)
        monkeypatch.setattr(
            server, "ALLOWED_HOSTS", (*server.ALLOWED_HOSTS, f"127.0.0.1:{port}")
        )
        base = f"http://127.0.0.1:{mp}/v1"
        monkeypatch.setenv("MUSERECALL_LOCAL_BASES", base)
        uv = uvicorn.Server(
            uvicorn.Config(
                server.create_server(service).streamable_http_app(),
                log_config=None,
                access_log=False,
            )
        )
        thread = threading.Thread(
            target=uv.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            for _ in range(100):
                if uv.started:
                    break
                time.sleep(0.02)
            assert uv.started
            with (
                running(
                    gateway.Gateway(
                        ("127.0.0.1", 0),
                        admin,
                        b"ui",
                        store=Store(tmp_path / "access/store"),
                    )
                ) as gp,
                httpx.Client(
                    base_url=f"http://127.0.0.1:{gp}",
                    headers={"Host": "localhost:18765"},
                    trust_env=False,
                    timeout=35,
                ) as client,
            ):
                auth = ("admin", admin)
                cfg = {
                    "provider": "compatible",
                    "base": base,
                    "key": secrets.token_hex(16),
                    "model": "chat",
                }
                response = client.post(
                    "/api/providers",
                    auth=auth,
                    json=dict(cfg, slot="chat", action="list"),
                )
                assert response.json() == {"models": ["chat", "embed"]}
                settings = {
                    "action": "save",
                    "chat": cfg,
                    "embedding": dict(cfg, model="embed"),
                }
                response = client.post("/api/providers", auth=auth, json=settings)
                assert response.status_code == 200, response.text
                assert cfg["key"] not in response.text
                assert client.get("/api/status", auth=auth).json()["ready"]
                if migration:
                    client.auth = auth
                    source = tmp_path / "source.jsonl"
                    checkpoint = tmp_path / "checkpoint.json"
                    source.write_text(
                        "".join(
                            json.dumps(
                                {"namespace": ns, "memory": "demo", "vector": [0]}
                            )
                            + "\n"
                            for ns in ["old", "old", "other"]
                        )
                    )
                    first = reindex.migrate(client, source, checkpoint)
                    assert first["verified"] == 2
                    assert reindex.migrate(client, source, checkpoint) == first
                    assert (
                        client.get("/api/status").json()["embedding"]["dimensions"] == 3
                    )
                    return
                issued = client.post(
                    "/api/tokens",
                    auth=auth,
                    json={
                        "name": "test",
                        "default": "work",
                        "scopes": {"work": "append"},
                    },
                ).json()
                headers = {
                    "Authorization": "Bearer " + issued["secret"],
                    "Accept": "application/json, text/event-stream",
                }
                msg = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "add_memory",
                        "arguments": {"text": "roundtrip"},
                    },
                }
                result = client.post("/mcp", headers=headers, json=msg)
                assert result.status_code == 200, result.text
                assert not result.json()["result"]["isError"], result.text
                assert (
                    client.get("/api/export?namespace=work", auth=auth).json()[
                        "memories"
                    ][0]["memory"]
                    == "roundtrip"
                )
                assert (
                    client.get("/api/export?namespace=personal", auth=auth).json()[
                        "memories"
                    ]
                    == []
                )
                groups = client.get("/api/namespaces", auth=auth).json()
                assert groups["available"]
                work = next(row for row in groups["namespaces"] if row["id"] == "work")
                assert work["count"] == 1 and "test" in work["tokens"]
                listed = client.get("/api/memories?namespace=work", auth=auth)
                assert listed.is_success and "roundtrip" in listed.text
                records = [{"namespace": "copy", "memory": "roundtrip"}]
                for preview in (True, False, False):
                    imported = client.post(
                        "/api/import",
                        auth=auth,
                        json={"records": records, "preview": preview},
                    )
                    assert imported.status_code == 200, imported.status_code
                assert imported.json()["skipped"] == 1
                assert (
                    len(
                        client.get("/api/export?namespace=copy", auth=auth).json()[
                            "memories"
                        ]
                    )
                    == 1
                )
                for fmt in ("json", "jsonl", "md", "csv", "zip"):
                    created = client.post(
                        "/api/exports",
                        auth=auth,
                        json={"namespaces": ["work"], "format": fmt},
                    )
                    assert created.status_code == 202
                    ident = created.json()["id"]
                    for _ in range(100):
                        job = next(
                            j
                            for j in client.get("/api/exports", auth=auth).json()[
                                "jobs"
                            ]
                            if j["id"] == ident
                        )
                        if job["status"] in ("done", "failed"):
                            break
                        time.sleep(0.02)
                    assert job["status"] == "done" and job["progress"] == 100, fmt
                    output = client.get(f"/api/exports/{ident}/download", auth=auth)
                    assert output.status_code == 200 and output.content
                    assert cfg["key"].encode() not in output.content
                    if fmt != "zip":
                        assert b"roundtrip" in output.content
                report = Path(os.environ.get("RECALL_REPORT_DIR", tmp_path / "reports"))
                script = (
                    Path(__file__).resolve().parents[1] / "gateway" / "acceptance.rb"
                )
                subprocess.run(
                    ["ruby", str(script), str(gp), str(report)],
                    timeout=45,
                    check=True,
                    env={
                        "PATH": os.environ["PATH"],
                        "HOME": str(tmp_path),
                        "RECALL_FIXTURE_ADMIN": admin,
                    },
                )
                assert (
                    json.loads((report / "acceptance.json").read_text())["passed"] == 11
                )
                settings["chat"]["key"] = ""
                settings["chat"]["model"] = "new-chat"
                assert (
                    client.post("/api/providers", auth=auth, json=settings).status_code
                    == 200
                )
                assert (
                    client.get("/api/status", auth=auth).json()["llm"]["model"]
                    == "new-chat"
                )
                settings["embedding"]["model"] = "different"
                assert (
                    client.post("/api/providers", auth=auth, json=settings).json()[
                        "error"
                    ]
                    == "embedding_locked"
                )
        finally:
            uv.should_exit = True
            thread.join(timeout=8)
            service.close()
    # Restore the actual offline engine and authorization volumes to a new path.
    import sys

    script = Path(__file__).resolve().parents[1] / "deploy/recall/operations.py"
    env_path = tmp_path / "runtime.env"
    env_path.touch(mode=0o600)
    env_path.write_text("MUSERECALL_ADMIN_SECRET=" + admin + "\n")

    def run_ops(*args):
        return subprocess.check_output(
            [sys.executable, "-I", str(script), *args, "--env", str(env_path)],
            text=True,
        ).strip()

    snapshot = tmp_path / "offline"
    restored = tmp_path / "restored"
    checksum = run_ops(
        "backup",
        "--version",
        server.APP_VERSION,
        "--offline",
        "--access",
        tmp_path / "access",
        "--memory",
        tmp_path / "memory",
        "--target",
        snapshot,
    )
    run_ops("restore", "--source", snapshot, "--sha256", checksum, "--target", restored)
    restored_store = Store(restored / "access/store")
    assert restored_store.authenticate(headers["Authorization"])["default"] == "work"
    assert (
        server.providers.load(restored / "memory/providers.json")["chat"]["model"]
        == "new-chat"
    )
    assert json.loads((snapshot / "manifest.json").read_text())["points"] == 2
