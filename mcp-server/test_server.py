"""服务边界单元测试；不连接 Ollama、不打开真实 Qdrant，不作为 Mem0 业务验收。

在独立环境安装固定运行依赖及 pytest 后运行：
PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider test_server.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import httpx
import pytest
from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult
from starlette.testclient import TestClient

import server

MEMORY_ID = "1d148e57-362b-4527-9b2f-f3c1d7ad67e6"
OTHER_ID = "28b14eda-fdbe-413d-bb06-7b41e57ab8b5"
PRIVATE_TEXT = "synthetic-private-memory-sentinel"
PRIVATE_QUERY = "synthetic-private-query-sentinel"
OWNER = "mem0-mcp:personal"


class EngineSpy:
    """只记录 SDK 边界调用和返回预设值，不模拟记忆推理或向量检索。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.item: object = {"id": MEMORY_ID, "memory": PRIVATE_TEXT, "user_id": OWNER}
        self.results: object = {"results": [dict(self.item)]}
        self.add_results: object = {
            "results": [{"id": MEMORY_ID, "memory": PRIVATE_TEXT, "event": "ADD"}],
        }
        self.fail_on: str | None = None
        self.entered: threading.Event | None = None
        self.release: threading.Event | None = None

    def _record(self, operation: str, **kwargs: object) -> None:
        self.calls.append((operation, kwargs))
        if operation == self.fail_on:
            raise RuntimeError(f"underlying exception: {PRIVATE_TEXT}; query={PRIVATE_QUERY}")

    def add(self, messages: str, *, user_id: str, infer: bool) -> object:
        self._record("add", messages=messages, user_id=user_id, infer=infer)
        return self.add_results

    def search(self, query: str, *, filters: dict[str, str], top_k: int) -> object:
        self._record("search", query=query, filters=filters, top_k=top_k)
        return self.results

    def get_all(self, *, filters: dict[str, str], top_k: int) -> object:
        self._record("get_all", filters=filters, top_k=top_k)
        return self.results

    def get(self, memory_id: str) -> object:
        self._record("get", memory_id=memory_id)
        if self.entered is not None:
            self.entered.set()
        if self.release is not None and not self.release.wait(timeout=3):
            raise RuntimeError("unit test synchronization timed out")
        return self.item

    def update(self, memory_id: str, *, text: str) -> object:
        self._record("update", memory_id=memory_id, text=text)
        return {"message": "updated"}

    def delete(self, memory_id: str) -> object:
        self._record("delete", memory_id=memory_id)
        return {"message": "deleted"}


@pytest.fixture
def engine() -> EngineSpy:
    return EngineSpy()


@pytest.fixture
def service(engine: EngineSpy) -> Iterator[server.MemoryService]:
    resource = server.ReadyEngine(engine=engine, embedding_dimensions=3, close=lambda: None)
    instance = server.MemoryService(factory=lambda: resource)
    instance.start()
    yield instance
    instance.close()


def tool_call(mcp: FastMCP, name: str, args: dict[str, object]) -> CallToolResult:
    result = asyncio.run(mcp.call_tool(name, args))
    assert isinstance(result, CallToolResult)
    return result


def assert_safe_error(result: CallToolResult) -> None:
    assert result.isError is True
    rendered = result.model_dump_json()
    assert PRIVATE_TEXT not in rendered
    assert PRIVATE_QUERY not in rendered
    assert "underlying exception" not in rendered
    assert "input_value" not in rendered


@pytest.mark.parametrize("namespace", ["personal", "project-42", "acceptance_20261117", "a.b", "a" * 64])
def test_namespace_is_exact_group_not_arbitrary_filter(namespace: str) -> None:
    args = server.validate_arguments("add_memory", {"text": "example", "namespace": namespace})
    assert args.namespace == namespace


@pytest.mark.parametrize("namespace", [
    "", " ", " personal", "personal ", "a/b", ".. /x", "*", "a:*", "a\nb", "a\x00b",
    "项目", "a" * 65, "Personal", None, 1, {"$ne": "personal"},
])
def test_invalid_namespace_never_reaches_engine(
    service: server.MemoryService, engine: EngineSpy, namespace: object,
) -> None:
    with pytest.raises(server.PublicToolError) as caught:
        service.execute("add_memory", {"text": PRIVATE_TEXT, "namespace": namespace})
    assert caught.value.code == "invalid_arguments"
    assert engine.calls == []


@pytest.mark.parametrize(("operation", "args"), [
    ("add_memory", {"text": ""}),
    ("add_memory", {"text": "  \n\t"}),
    ("add_memory", {"text": "x\x00y"}),
    ("add_memory", {"text": 42}),
    ("add_memory", {"text": PRIVATE_TEXT, "infer": "false"}),
    ("add_memory", {"text": PRIVATE_TEXT, "infer": 0}),
    ("search_memories", {"query": ""}),
    ("search_memories", {"query": "\t"}),
    ("search_memories", {"query": "x" * (server.MAX_QUERY_LENGTH + 1)}),
    ("search_memories", {"query": {"private": PRIVATE_QUERY}}),
    ("list_memories", {"limit": 0}),
    ("list_memories", {"limit": server.MAX_LIMIT + 1}),
    ("list_memories", {"limit": True}),
    ("list_memories", {"limit": 1.5}),
    ("list_memories", {"limit": "10"}),
    ("get_memory", {"memory_id": "not-a-uuid"}),
    ("get_memory", {"memory_id": MEMORY_ID.upper()}),
    ("get_memory", {"memory_id": MEMORY_ID.replace("-", "")}),
    ("get_memory", {"memory_id": None}),
    ("update_memory", {"memory_id": MEMORY_ID, "text": "\n"}),
    ("delete_memory", {}),
    ("list_memories", {"user_id": "someone-else"}),
    ("search_memories", {"query": PRIVATE_QUERY, "filters": {"user_id": "*"}}),
])
def test_bad_parameters_and_override_fields_are_rejected_before_io(
    service: server.MemoryService, engine: EngineSpy, operation: str, args: dict[str, object],
) -> None:
    with pytest.raises(server.PublicToolError) as caught:
        service.execute(operation, args)
    assert caught.value.code == "invalid_arguments"
    assert PRIVATE_TEXT not in str(caught.value)
    assert PRIVATE_QUERY not in str(caught.value)
    assert engine.calls == []


def test_add_uses_default_owner_and_real_inference_by_default(
    service: server.MemoryService, engine: EngineSpy,
) -> None:
    service.execute("add_memory", {"text": PRIVATE_TEXT})
    assert engine.calls == [("add", {"messages": PRIVATE_TEXT, "user_id": OWNER, "infer": True})]


def test_raw_add_is_explicit_and_preserves_text(service: server.MemoryService, engine: EngineSpy) -> None:
    text = "  original text\n"
    service.execute("add_memory", {"text": text, "namespace": "project-a", "infer": False})
    assert engine.calls == [("add", {"messages": text, "user_id": "mem0-mcp:project-a", "infer": False})]


@pytest.mark.parametrize(("operation", "expected", "extra"), [
    ("search_memories", "search", {"query": PRIVATE_QUERY}),
    ("list_memories", "get_all", {}),
])
def test_mem0_v221_queries_use_filters_and_top_k(
    service: server.MemoryService, engine: EngineSpy,
    operation: str, expected: str, extra: dict[str, object],
) -> None:
    engine.results = {"results": [{"id": MEMORY_ID, "memory": PRIVATE_TEXT, "user_id": "mem0-mcp:project-a"}]}
    payload = service.execute(operation, {"namespace": "project-a", "limit": 7, **extra})
    method, kwargs = engine.calls[0]
    assert method == expected
    assert kwargs["filters"] == {"user_id": "mem0-mcp:project-a"}
    assert kwargs["top_k"] == 7
    assert "user_id" not in kwargs
    assert "limit" not in kwargs
    assert payload["namespace"] == "project-a"


@pytest.mark.parametrize("operation", ["search_memories", "list_memories"])
def test_results_with_wrong_or_missing_owner_fail_closed(
    service: server.MemoryService, engine: EngineSpy, operation: str,
) -> None:
    args = {"query": PRIVATE_QUERY} if operation == "search_memories" else {}
    for owner in ("mem0-mcp:other", None):
        engine.results = {"results": [{"id": MEMORY_ID, "memory": PRIVATE_TEXT, "user_id": owner}]}
        with pytest.raises(server.PublicToolError) as caught:
            service.execute(operation, args)
        assert caught.value.code == "operation_failed"
        assert PRIVATE_TEXT not in str(caught.value)


@pytest.mark.parametrize("operation", ["get_memory", "update_memory", "delete_memory"])
@pytest.mark.parametrize("item", [
    None,
    {"id": MEMORY_ID, "memory": PRIVATE_TEXT, "user_id": "mem0-mcp:other"},
    {"id": MEMORY_ID, "memory": PRIVATE_TEXT, "metadata": {"user_id": OWNER}},
])
def test_get_update_delete_check_top_level_owner_and_share_missing_error(
    service: server.MemoryService, engine: EngineSpy, operation: str, item: object,
) -> None:
    engine.item = item
    args = {"memory_id": MEMORY_ID}
    if operation == "update_memory":
        args["text"] = "replacement"
    with pytest.raises(server.PublicToolError) as caught:
        service.execute(operation, args)
    assert caught.value.code == "not_found"
    assert engine.calls == [("get", {"memory_id": MEMORY_ID})]
    assert PRIVATE_TEXT not in str(caught.value)


@pytest.mark.parametrize("operation", ["get_memory", "update_memory", "delete_memory"])
def test_unexpected_returned_id_does_not_allow_mutation(
    service: server.MemoryService, engine: EngineSpy, operation: str,
) -> None:
    engine.item = {"id": OTHER_ID, "memory": PRIVATE_TEXT, "user_id": OWNER}
    args = {"memory_id": MEMORY_ID}
    if operation == "update_memory":
        args["text"] = "replacement"
    with pytest.raises(server.PublicToolError):
        service.execute(operation, args)
    assert len(engine.calls) == 1


@pytest.mark.parametrize("operation", ["update_memory", "delete_memory"])
def test_owned_mutation_uses_verified_id(service: server.MemoryService, engine: EngineSpy, operation: str) -> None:
    args = {"memory_id": MEMORY_ID}
    if operation == "update_memory":
        args["text"] = "replacement"
    result = service.execute(operation, args)
    assert engine.calls[0] == ("get", {"memory_id": MEMORY_ID})
    expected = ("update", {"memory_id": MEMORY_ID, "text": "replacement"}) if operation == "update_memory" else (
        "delete", {"memory_id": MEMORY_ID},
    )
    assert engine.calls[1] == expected
    assert result["updated" if operation == "update_memory" else "deleted"] is True


def test_success_returns_only_intended_memory_fields(service: server.MemoryService, engine: EngineSpy) -> None:
    engine.item = {
        "id": MEMORY_ID, "user_id": OWNER, "memory": "allowed response",
        "hash": "internal", "metadata": {"prompt": PRIVATE_TEXT}, "debug": PRIVATE_QUERY,
    }
    result = service.execute("get_memory", {"memory_id": MEMORY_ID})
    assert result == {"namespace": "personal", "memory": {"id": MEMORY_ID, "memory": "allowed response"}}


@pytest.mark.parametrize(("operation", "failure", "args"), [
    ("add_memory", "add", {"text": PRIVATE_TEXT}),
    ("search_memories", "search", {"query": PRIVATE_QUERY}),
    ("list_memories", "get_all", {}),
    ("get_memory", "get", {"memory_id": MEMORY_ID}),
    ("update_memory", "update", {"memory_id": MEMORY_ID, "text": PRIVATE_TEXT}),
    ("delete_memory", "delete", {"memory_id": MEMORY_ID}),
])
def test_engine_exceptions_become_safe_tool_errors_and_private_logs(
    service: server.MemoryService, engine: EngineSpy, caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch, operation: str, failure: str, args: dict[str, object],
) -> None:
    engine.fail_on = failure
    monkeypatch.setattr(server.LOGGER, "handlers", [caplog.handler])
    monkeypatch.setattr(server.LOGGER, "propagate", False)
    with caplog.at_level(logging.ERROR, logger="mem0_mcp"):
        with pytest.raises(server.PublicToolError) as caught:
            service.execute(operation, args)
    assert caught.value.code == "operation_failed"
    assert caught.value.__suppress_context__ is True
    rendered = str(caught.value) + caplog.text
    assert PRIVATE_TEXT not in rendered
    assert PRIVATE_QUERY not in rendered
    assert "underlying exception" not in rendered
    assert service.health()["last_operation_ok"] is False


@pytest.mark.parametrize("value", [None, [], {"results": None}, {"results": [PRIVATE_TEXT]}])
def test_unexpected_engine_output_does_not_pass_as_success(
    service: server.MemoryService, engine: EngineSpy, value: object,
) -> None:
    engine.results = value
    with pytest.raises(server.PublicToolError) as caught:
        service.execute("list_memories", {})
    assert caught.value.code == "operation_failed"


def test_empty_inference_result_is_not_invented_memory(service: server.MemoryService, engine: EngineSpy) -> None:
    engine.add_results = {"results": []}
    assert service.execute("add_memory", {"text": "no facts"})["results"] == []


def test_ownership_check_and_write_cannot_interleave_with_another_engine_call(
    service: server.MemoryService, engine: EngineSpy,
) -> None:
    entered, release, contender_started = threading.Event(), threading.Event(), threading.Event()
    engine.entered, engine.release = entered, release

    def list_contender() -> object:
        contender_started.set()
        return service.execute("list_memories", {})

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(service.execute, "update_memory", {"memory_id": MEMORY_ID, "text": "replacement"})
        try:
            assert entered.wait(timeout=3)
            second = pool.submit(list_contender)
            assert contender_started.wait(timeout=3)
            assert [operation for operation, _ in engine.calls] == ["get"]
        finally:
            release.set()
        first.result(timeout=3)
        second.result(timeout=3)
    assert [operation for operation, _ in engine.calls] == ["get", "update", "get_all"]


def test_start_is_once_under_concurrency_and_close_is_idempotent(engine: EngineSpy) -> None:
    closer = Mock()
    factory = Mock(return_value=server.ReadyEngine(engine, 3, closer))
    instance = server.MemoryService(factory)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: instance.start(), range(8)))
    factory.assert_called_once_with()
    instance.close()
    instance.close()
    closer.assert_called_once_with()
    assert instance.health()["ready"] is False


def test_start_failure_is_redacted_and_never_ready() -> None:
    def failing_factory() -> server.ReadyEngine:
        raise RuntimeError(PRIVATE_TEXT)

    instance = server.MemoryService(failing_factory)
    with pytest.raises(server.PublicToolError) as caught:
        instance.start()
    assert caught.value.code == "startup_failed"
    assert PRIVATE_TEXT not in str(caught.value)
    assert instance.health()["ready"] is False


def test_unstarted_service_refuses_tools_without_io() -> None:
    factory = Mock()
    instance = server.MemoryService(factory)
    with pytest.raises(server.PublicToolError) as caught:
        instance.execute("list_memories", {})
    assert caught.value.code == "not_ready"
    factory.assert_not_called()


def test_dimension_is_measured_instead_of_assumed() -> None:
    measured = server.embedding_dimensions({"data": [{"embedding": [0.1, -0.2, 0.3, 0.4, 0.5]}]})
    assert measured == 5
    config = server.memory_config(measured)
    assert config["embedder"]["config"]["openai_base_url"] == server.EMBEDDING_BASE_URL
    assert config["vector_store"]["config"]["embedding_model_dims"] == 5
    assert config["vector_store"]["config"]["path"] == str(server.DATA_DIR / 'qdrant')
    assert config["history_db_path"] == str(server.DATA_DIR / 'history.db')
    assert config["llm"]["config"]["openai_base_url"] == server.LLM_BASE_URL


@pytest.mark.parametrize("payload", [
    None, {}, {"embedding": [0.1]}, {"embeddings": []}, {"embeddings": [[1.0], [1.0]]},
    {"embeddings": [[]]}, {"embeddings": [[0, 0.0]]}, {"embeddings": [[True]]},
    {"embeddings": [["1"]]}, {"embeddings": [[float("nan")]]},
    {"embeddings": [[float("inf")]]}, {"embeddings": [[1.0] * (server.MAX_EMBEDDING_DIMENSIONS + 1)]},
])
def test_invalid_actual_embedding_prevents_configuration(payload: object) -> None:
    if isinstance(payload, dict) and 'embeddings' in payload:
        payload = {'data': [{'embedding': item} for item in payload['embeddings']]}
    with pytest.raises(ValueError):
        server.embedding_dimensions(payload)


@pytest.mark.parametrize("dimensions", [None, 0, -1, True, "1024", server.MAX_EMBEDDING_DIMENSIONS + 1])
def test_invalid_dimension_cannot_build_config(dimensions: object) -> None:
    with pytest.raises(ValueError):
        server.memory_config(dimensions)


@pytest.fixture(autouse=True)
def model_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for provider in ('LLM', 'EMBEDDING'):
        monkeypatch.setattr(server, provider + '_API_KEY', 'fixture')
        monkeypatch.setattr(server, provider + '_MODEL', 'mock')
        monkeypatch.setattr(server, provider + '_BASE_URL', 'https://model.invalid/v1')


def test_model_preflight_uses_fixed_safe_probes_and_actual_dimensions(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == '/v1/embeddings':
            return httpx.Response(200, json={'data': [{'embedding': [0.5, 0.25, -0.5]}]})
        if request.url.path == '/v1/chat/completions':
            return httpx.Response(200, json={'choices': [{'message': {'content': '{}'}}]})
        raise AssertionError("unexpected preflight endpoint")

    original_client = httpx.Client

    def make_client(**kwargs: object) -> httpx.Client:
        assert kwargs["trust_env"] is False
        return original_client(**kwargs, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(server.httpx, "Client", make_client)
    assert server.probe_models() == 3
    assert [request.url.path for request in requests] == ['/v1/embeddings', '/v1/chat/completions']
    assert json.loads(requests[0].content) == {"model": server.EMBEDDING_MODEL, "input": server.PROBE_TEXT}
    warmup = json.loads(requests[1].content)
    assert warmup["messages"][0]["role"] == "system"
    assert warmup['response_format'] == {'type': 'json_object'}
    assert warmup['max_tokens'] == server.WARMUP_OUTPUT_TOKENS
    rendered = b"".join(request.content for request in requests).decode()
    assert PRIVATE_TEXT not in rendered
    assert PRIVATE_QUERY not in rendered


def test_missing_model_does_not_trigger_pull_or_open_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        return httpx.Response(200, json={"models": []})

    original_client = httpx.Client
    monkeypatch.setattr(server.httpx, "Client", lambda **kwargs: original_client(
        **kwargs, transport=httpx.MockTransport(handler),
    ))
    with pytest.raises(ValueError):
        server.probe_models()
    assert requests == ['/v1/embeddings']


def test_protocol_tools_are_exactly_six_and_use_stateless_json(service: server.MemoryService) -> None:
    mcp = server.create_server(service)
    tools = asyncio.run(mcp.list_tools())
    assert {tool.name for tool in tools} == set(server.ARGUMENT_MODELS)
    assert "delete_all" not in {tool.name for tool in tools}
    assert mcp.settings.host == "127.0.0.1"
    assert mcp.settings.port == 8765
    assert mcp.settings.streamable_http_path == "/mcp"
    assert mcp.settings.json_response is True
    assert mcp.settings.stateless_http is True
    assert mcp.settings.transport_security.enable_dns_rebinding_protection is True
    schemas = {tool.name: tool.inputSchema for tool in tools}
    assert schemas["add_memory"]["properties"]["namespace"]["default"] == "personal"
    assert schemas["add_memory"]["properties"]["infer"]["default"] is True
    assert schemas["list_memories"]["properties"]["limit"]["maximum"] == server.MAX_LIMIT


@pytest.mark.parametrize(("name", "args"), [
    ("add_memory", {"text": {"private": PRIVATE_TEXT}}),
    ("search_memories", {"query": [PRIVATE_QUERY]}),
    ("update_memory", {"memory_id": MEMORY_ID, "text": PRIVATE_TEXT, "namespace": "*"}),
    ("add_memory", {"text": PRIVATE_TEXT, "unrecognized": PRIVATE_QUERY}),
    ("list_memories", {"limit": True}),
    ("delete_all", {"namespace": PRIVATE_TEXT}),
    (PRIVATE_QUERY, {}),
])
def test_sdk_parameter_errors_are_iserror_without_input_echo(
    service: server.MemoryService, engine: EngineSpy, name: str, args: dict[str, object],
) -> None:
    result = tool_call(server.create_server(service), name, args)
    assert_safe_error(result)
    assert engine.calls == []


def test_sdk_engine_failure_iserror_and_success_is_structured_json(
    service: server.MemoryService, engine: EngineSpy,
) -> None:
    mcp = server.create_server(service)
    engine.fail_on = "search"
    assert_safe_error(tool_call(mcp, "search_memories", {"query": PRIVATE_QUERY}))
    engine.fail_on = None
    result = tool_call(mcp, "get_memory", {"memory_id": MEMORY_ID})
    assert result.isError is False
    assert result.structuredContent["memory"]["id"] == MEMORY_ID
    assert json.loads(result.content[0].text) == result.structuredContent


@pytest.mark.parametrize("owner", [None, "mem0-mcp:other"])
def test_sdk_missing_and_cross_namespace_id_share_same_error(
    service: server.MemoryService, engine: EngineSpy, owner: str | None,
) -> None:
    engine.item = None if owner is None else {"id": MEMORY_ID, "user_id": owner, "memory": PRIVATE_TEXT}
    result = tool_call(server.create_server(service), "delete_memory", {"memory_id": MEMORY_ID})
    assert_safe_error(result)
    assert result.content[0].text == server.MESSAGES["not_found"]


def test_sdk_unexpected_exception_is_also_redacted(
    service: server.MemoryService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail(*args: object, **kwargs: object) -> object:
        raise RuntimeError(PRIVATE_TEXT + PRIVATE_QUERY)

    monkeypatch.setattr(FastMCP, "call_tool", fail)
    result = tool_call(server.create_server(service), "list_memories", {})
    assert_safe_error(result)


@pytest.mark.parametrize("host", server.ALLOWED_HOSTS)
def test_exact_allowlist_hosts_can_access_health(service: server.MemoryService, host: str) -> None:
    app = server.create_server(service).streamable_http_app()
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        response = client.get("/health", headers={"host": host})
    assert response.status_code == 200
    assert response.headers["x-app-version"] == server.APP_VERSION
    payload = response.json()
    assert payload["ready"] is True
    assert payload["embedding"]["dimensions"] == 3
    assert PRIVATE_TEXT not in response.text
    assert PRIVATE_QUERY not in response.text
    assert "memories" not in payload


def test_health_returns_503_without_engine_or_model_probes() -> None:
    factory = Mock()
    instance = server.MemoryService(factory)
    app = server.create_server(instance).streamable_http_app()
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        response = client.get("/health")
    assert response.status_code == 503
    assert response.json()["embedding"]["dimensions"] is None
    assert response.json()["llm"]["ready"] is False
    factory.assert_not_called()


@pytest.mark.parametrize("path", ["/health", "/mcp"])
@pytest.mark.parametrize("host", [
    "evil.example", "localhost.evil.example:8765", "127.0.0.1:9999", "[::1]:9999",
    "private.example.evil.example", "private.example:8444",
])
def test_rebinding_hosts_are_rejected_for_both_routes(
    service: server.MemoryService, path: str, host: str,
) -> None:
    app = server.create_server(service).streamable_http_app()
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        response = client.get(path, headers={"host": host})
    assert response.status_code == 421


@pytest.mark.parametrize("path", ["/health", "/mcp"])
@pytest.mark.parametrize("origin", [
    "null", "https://evil.example", "http://localhost:9999", "https://private.example.evil.example",
    "https://private.example:8444", "http://private.example:8443",
])
def test_unknown_origins_are_rejected(service: server.MemoryService, path: str, origin: str) -> None:
    app = server.create_server(service).streamable_http_app()
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        response = client.get(path, headers={"origin": origin})
    assert response.status_code == 403


@pytest.mark.parametrize("origin", [
    "http://localhost:8765", "http://127.0.0.1:8765", "http://[::1]:8765",
])
def test_expected_local_and_private_https_origins_are_accepted(
    service: server.MemoryService, origin: str,
) -> None:
    app = server.create_server(service).streamable_http_app()
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        response = client.get("/health", headers={"origin": origin})
    assert response.status_code == 200


def test_allowlists_have_no_wildcards() -> None:
    assert all("*" not in host for host in server.ALLOWED_HOSTS)
    assert all("*" not in origin for origin in server.ALLOWED_ORIGINS)


def test_health_never_reads_memories(service: server.MemoryService, engine: EngineSpy) -> None:
    payload = service.health()
    assert payload["app_version"] == server.APP_VERSION
    assert payload["engine"]["version"] == "2.2.1"
    assert engine.calls == []


def test_telemetry_is_disabled_before_mem0_import() -> None:
    assert server.os.environ["MEM0_TELEMETRY"] == "false"
    assert server.os.environ["MEM0_TELEMETRY_SAMPLE_RATE"] == "0"


def test_oversized_text_returns_explicit_length_error_without_leaking_input(
    service: server.MemoryService, engine: EngineSpy,
) -> None:
    with pytest.raises(server.PublicToolError) as caught:
        service.execute("add_memory", {"text": PRIVATE_TEXT + ("x" * server.MAX_TEXT_LENGTH)})
    assert caught.value.code == "text_too_long"
    assert str(server.MAX_TEXT_LENGTH) in str(caught.value)
    assert PRIVATE_TEXT not in str(caught.value)
    assert engine.calls == []
