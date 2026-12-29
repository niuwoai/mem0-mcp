"""HTTP policy and job contract tests. Only synthetic data and temporary SQLite files."""

import json
import secrets
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from access import Store
from gateway import VERSION, create_app
from export_queue import LIFETIME, Operations


@pytest.fixture
def api(tmp_path: Path):
    admin = secrets.token_urlsafe(32)
    store = Store(tmp_path)
    calls = []

    def fixture(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append(path)
        assert "authorization" not in request.headers
        if path == "/mcp":
            data = json.loads(request.content)
            if data["method"] == "tools/list":
                result = {
                    "tools": [
                        {
                            "inputSchema": {
                                "properties": {
                                    "namespace": {"default": "personal"},
                                    "infer": {"default": True},
                                }
                            }
                        }
                    ]
                }
            else:
                result = {"structuredContent": data["params"]["arguments"]}
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": 1, "result": result}
            )
        assert "x-admin" in request.headers
        if path == "/internal/data/inventory":
            return httpx.Response(
                200, json={"work": {"count": 3, "updated_at": 1700000000}}
            )
        if path == "/internal/export":
            return httpx.Response(200, json={"memories": []})
        if path == "/internal/data/generate":
            assert json.loads(request.content)["namespaces"] == ["work"]
            if calls.count(path) == 1:
                return httpx.Response(503)
            return httpx.Response(200, content=b"{}")
        raise AssertionError("Unexpected internal endpoint")

    with TestClient(
        create_app(admin, b"console", store, transport=httpx.MockTransport(fixture)),
        base_url="http://localhost:18765",
    ) as client:
        yield client, ("admin", admin), calls, store


def test_admin_token_and_archive_boundaries(api):
    client, owner, calls, store = api
    assert client.get("/health").headers["x-app-version"] == VERSION
    assert client.get("/api/namespaces").status_code == 401
    assert (
        client.get(
            "/api/audit", auth=owner, headers={"Origin": "https://invalid.example"}
        ).status_code
        == 403
    )
    group = {
        "id": "work",
        "display_name": "Office",
        "note": "synthetic",
        "archived": False,
    }
    assert client.post("/api/namespaces", json=group, auth=owner).is_success
    settings = {
        "name": "synthetic",
        "note": "confidential note",
        "default": "work",
        "scopes": {"work": ["search", "export"]},
    }
    issued = client.post("/api/tokens", json=settings, auth=owner).json()
    url = "/api/tokens/" + issued["id"]
    bearer = {"Authorization": "Bearer " + issued["secret"]}
    assert client.get("/api/audit", headers=bearer).status_code == 401
    assert client.get("/api/export?namespace=work", headers=bearer).status_code == 200
    assert (
        client.get(
            "/api/export?namespace=work&namespace=private", headers=bearer
        ).status_code
        == 403
    )
    assert client.get("/api/export?all=1", headers=bearer).status_code == 403
    assert calls.count("/internal/export") == 1
    assert client.get("/api/exports", headers=bearer).status_code == 401
    msg = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "search_memories",
            "arguments": {"query": "private test query"},
        },
    }
    assert (
        client.post("/mcp", headers=bearer, json=msg).json()["result"][
            "structuredContent"
        ]["namespace"]
        == "work"
    )
    discovery = client.post(
        "/mcp", headers=bearer, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    ).json()
    assert (
        discovery["result"]["tools"][0]["inputSchema"]["properties"]["namespace"][
            "default"
        ]
        == "work"
    )
    assert client.post("/mcp", headers=bearer, json=[msg, msg]).status_code == 400
    assert (
        client.post(
            "/mcp", headers=bearer, json=msg | {"params": {"name": "get_memory"}}
        ).status_code
        == 403
    )
    assert client.post(url + "/disable", json={}, auth=owner).is_success
    assert client.post("/mcp", headers=bearer, json=msg).status_code == 401
    assert client.post(url + "/enable", json={}, auth=owner).is_success
    assert client.post(
        url + "/edit", json=settings | {"scopes": {"*": "read"}}, auth=owner
    ).is_success
    assert client.get("/api/export?namespace=work", headers=bearer).status_code == 403
    rotated = client.post(url + "/rotate", json={}, auth=owner).json()["secret"]
    assert client.post("/mcp", headers=bearer, json=msg).status_code == 401
    bearer = {"Authorization": "Bearer " + rotated}
    assert client.post("/mcp", headers=bearer, json=msg).is_success
    assert client.post(
        "/api/namespaces", json=group | {"archived": True}, auth=owner
    ).is_success
    assert client.post("/mcp", headers=bearer, json=msg).status_code == 403
    assert (
        client.post(
            "/api/memories",
            json={"text": "private test query", "namespace": "work"},
            auth=owner,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/namespaces/work/remove", json={"confirmation": "work"}, auth=owner
        ).status_code
        >= 400
    )
    assert client.get("/api/export?namespace=work", auth=owner).is_success
    assert client.post("/api/namespaces", json=group, auth=owner).is_success
    assert client.post("/mcp", headers=bearer, json=msg).is_success
    assert client.get("/api/tokens", auth=owner).json()["tokens"][0]["calls"] >= 1
    audit = client.get("/api/audit", auth=owner)
    for private in (
        issued["secret"],
        rotated,
        owner[1],
        settings["note"],
        "private test query",
    ):
        assert private not in audit.text
    assert any(row["status"] == 403 for row in audit.json()["events"])
    assert client.delete(url, auth=owner).status_code == 204
    assert client.post(url + "/enable", json={}, auth=owner).status_code >= 400
    assert not store.authenticate(bearer["Authorization"])


def test_background_retry_download_and_expiry(api):
    client, owner, calls, store = api

    def wait(ident: str) -> str:
        for _ in range(100):
            jobs = client.get("/api/exports", auth=owner).json()["jobs"]
            job = next(j for j in jobs if j["id"] == ident)
            if job["status"] not in ("running", "queued"):
                return job["status"]
            time.sleep(0.02)
        pytest.fail("job never finished")

    path = "/api/exports"
    assert client.post(path, json={"format": "json"}, auth=owner).status_code == 400
    ident = client.post(
        path, json={"format": "json", "namespaces": ["work"]}, auth=owner
    ).json()["id"]
    assert wait(ident) == "failed"
    ident = client.post(f"{path}/{ident}/retry", json={}, auth=owner).json()["id"]
    assert wait(ident) == "done"
    url = f"{path}/{ident}/download"
    assert client.get(url).status_code == 401
    result = client.get(url, auth=owner)
    assert "attachment" in result.headers["content-disposition"] and result.json() == {}
    with httpx.Client() as http:
        ops = Operations(store.path, http, {})
        with ops.db() as db:
            db.execute(
                "UPDATE export_jobs SET updated_at=unixepoch()-? WHERE id=?",
                (LIFETIME + 1, ident),
            )
        ops.cleanup()
        assert not (ops.files / (ident + ".ready")).exists()
    assert client.get(url, auth=owner).status_code == 404


def test_audit_cursor(api):
    client, owner, _, store = api
    with httpx.Client() as http:
        ops = Operations(store.path, http, {})
        for _ in range(52):
            ops.audit("test", 200)
        with ops.db() as db:
            plan = db.execute(
                "EXPLAIN QUERY PLAN SELECT id FROM audit_logs WHERE action=? AND id<? ORDER BY id DESC LIMIT 51",
                ("test", 100),
            ).fetchall()
            assert any("idx_audit_logs_action_id" in row["detail"] for row in plan)
    first = client.get("/api/audit?action=test", auth=owner).json()
    second = client.get(
        "/api/audit?action=test&before=" + str(first["next"]), auth=owner
    ).json()
    assert (
        len(first["events"]) == 50
        and len(second["events"]) == 2
        and second["next"] is None
    )
    assert second["events"][0]["id"] < first["events"][-1]["id"]
