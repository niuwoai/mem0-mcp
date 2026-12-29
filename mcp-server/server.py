"""个人共享记忆 MCP，Python 3.11+，单进程启动：python server.py。

依赖由 requirements.lock 固定。聊天和向量服务使用 OpenAI 兼容接口。
管理操作和 MCP 共享同一引擎锁，避免多个客户端同时打开本地向量库。

仅供本机网关调用。namespace 是逻辑分组，权限由对外网关执行。
本文件不会读取旧 SQLite 数据，不提供 delete_all，不自动迁移旧服务。
"""

from __future__ import annotations

import base64
import hmac
import json
import logging
import math
import os
import re
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Protocol
from uuid import UUID

# 必须先于任何 mem0 import；禁用事件、遥测向量库和远程营销提示。
os.environ["MEM0_TELEMETRY"] = "false"
os.environ["MEM0_TELEMETRY_SAMPLE_RATE"] = "0"
os.environ.setdefault("MEM0_DIR", str(Path.home() / '.mem0-mcp' / 'data'))

import anyio
import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecurityMiddleware, TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from snapshot import FORMATS, download, snapshot
import inventory
import providers
import transfer

APP_VERSION = "0.5.0-rc2"
MEM0_VERSION = "2.2.1"
MCP_VERSION = "1.30.0"
LLM_BASE_URL = os.environ.get("MEM0_LLM_BASE_URL", "").rstrip("/")
LLM_MODEL = os.environ.get("MEM0_LLM_MODEL", "").strip()
LLM_API_KEY = os.environ.get("MEM0_LLM_API_KEY", "").strip()
EMBEDDING_BASE_URL = os.environ.get("MEM0_EMBED_BASE_URL", "").rstrip("/")
EMBEDDING_MODEL = os.environ.get("MEM0_EMBED_MODEL", "").strip()
EMBEDDING_API_KEY = os.environ.get("MEM0_EMBED_API_KEY", "").strip()
DATA_DIR = Path(os.environ['MEM0_DIR']).expanduser().resolve()
PROVIDER_FILE = Path(os.environ.get('MUSERECALL_PROVIDER_FILE', DATA_DIR.parent / 'providers.json'))


def environment_models() -> dict:
    return {
        'chat': dict(provider='compatible', base=LLM_BASE_URL, model=LLM_MODEL, key=LLM_API_KEY),
        'embedding': dict(provider='compatible', base=EMBEDDING_BASE_URL, model=EMBEDDING_MODEL, key=EMBEDDING_API_KEY),
    }


def configured_models() -> dict:
    return providers.load(PROVIDER_FILE) if PROVIDER_FILE.exists() else environment_models()


QDRANT_PATH = DATA_DIR / "qdrant"
HISTORY_PATH = DATA_DIR / "history.db"
COLLECTION_NAME = "mem0_mcp"
DEFAULT_NAMESPACE = "personal"
USER_ID_PREFIX = "mem0-mcp:"
HOST = "127.0.0.1"
PORT = 8765
MAX_TEXT_LENGTH = 8_000
MAX_QUERY_LENGTH = 1_000
MAX_NAMESPACE_LENGTH = 64
MAX_LIMIT = 100
MAX_EMBEDDING_DIMENSIONS = 65_536
MAX_REQUEST_BYTES = 128 * 1024
API_TIMEOUT_SECONDS = 120.0
MAX_LLM_OUTPUT_TOKENS = 1024
WARMUP_OUTPUT_TOKENS = 32
LLM_INSTRUCTIONS = "记忆正文必须使用新消息的原始语言。中文输入的 text 字段必须输出简体中文，不能翻译成英文；英文输入保留英文。提取简短事实，去掉问候和对话结束语。示例仅说明 JSON 结构，不要模仿示例的语言。"
PROBE_TEXT = "Mem0 MCP readiness probe."
NAMESPACE_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,63}$"
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]")
ALLOWED_HOSTS = (
    *LOOPBACK_HOSTS,
    *(f"{host}:{PORT}" for host in LOOPBACK_HOSTS),
)
ALLOWED_ORIGINS = (
    *(f"{scheme}://{host}" for scheme in ("http", "https") for host in LOOPBACK_HOSTS),
    *(f"{scheme}://{host}:{PORT}" for scheme in ("http", "https") for host in LOOPBACK_HOSTS),
)

# 所有公开消息集中在此，不插入参数、记忆、底层异常或模型输出。
MESSAGES = {
    "invalid_arguments": "参数无效：请按工具 schema 提供非空文本、有效 namespace、UUID 与合法 limit。",
    "text_too_long": f"文本过长：单条记忆最多 {MAX_TEXT_LENGTH} 字符，请精简或拆成多条后重试。",
    "not_found": "该 namespace 中没有这条记忆。",
    "not_ready": "记忆引擎尚未就绪，请稍后重试。",
    "operation_failed": "记忆操作失败，请检查服务健康状态；写操作请先核对结果再决定是否重试。",
    "unknown_tool": "工具不存在。",
    "startup_failed": "记忆服务启动失败，请检查固定依赖、模型服务和数据目录权限。",
}
LOGGER = logging.getLogger("mem0_mcp")
NOISY_LOG_PREFIXES = (
    "mem0", "mcp", "ollama", "httpx", "httpcore", "qdrant_client", "posthog",
    "urllib3", "uvicorn", "openai", "fastembed",
)


def configure_private_logging() -> None:
    """独立进程只输出白名单事件，阻断 SDK 的 prompt/查询/异常日志。"""
    logging.basicConfig(handlers=[logging.NullHandler()], level=logging.CRITICAL + 1, force=True)
    for name, item in logging.Logger.manager.loggerDict.items():
        if isinstance(item, logging.Logger) and name.startswith(NOISY_LOG_PREFIXES):
            item.handlers.clear()
            item.setLevel(logging.CRITICAL + 1)
            item.propagate = True
    LOGGER.handlers.clear()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(message)s"))
    LOGGER.addHandler(handler)
    LOGGER.propagate = False
    LOGGER.setLevel(logging.INFO)


def log_event(event: str, operation: str | None = None) -> None:
    fields = {"event": event, "app_version": APP_VERSION}
    if operation is not None:
        fields["operation"] = operation
    LOGGER.error(json.dumps(fields, ensure_ascii=False))


class PublicToolError(ToolError):
    """只接受本地白名单消息，不携带下层异常或输入。"""

    def __init__(self, code: str):
        self.code = code
        super().__init__(MESSAGES[code])


def nonblank(value: str) -> str:
    if not value.strip() or "\x00" in value:
        raise ValueError("text must be nonblank and contain no NUL")
    return value


def canonical_uuid(value: str) -> str:
    if str(UUID(value)) != value:
        raise ValueError("memory_id must be a canonical UUID")
    return value


Namespace = Annotated[str, Field(strict=True, min_length=1, max_length=MAX_NAMESPACE_LENGTH,
                                 pattern=NAMESPACE_PATTERN)]
MemoryText = Annotated[str, Field(strict=True, min_length=1, max_length=MAX_TEXT_LENGTH),
                       AfterValidator(nonblank)]
SearchQuery = Annotated[str, Field(strict=True, min_length=1, max_length=MAX_QUERY_LENGTH),
                        AfterValidator(nonblank)]
MemoryId = Annotated[str, Field(strict=True, min_length=36, max_length=36), AfterValidator(canonical_uuid)]
ResultLimit = Annotated[int, Field(strict=True, ge=1, le=MAX_LIMIT)]
Infer = Annotated[bool, Field(strict=True)]


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    namespace: Namespace = DEFAULT_NAMESPACE


class AddArguments(Arguments):
    text: MemoryText
    infer: Infer = True


class SearchArguments(Arguments):
    query: SearchQuery
    limit: ResultLimit = 10


class ListArguments(Arguments):
    limit: ResultLimit = 20


class IdArguments(Arguments):
    memory_id: MemoryId


class UpdateArguments(IdArguments):
    text: MemoryText


ARGUMENT_MODELS: dict[str, type[Arguments]] = {
    "add_memory": AddArguments,
    "search_memories": SearchArguments,
    "list_memories": ListArguments,
    "get_memory": IdArguments,
    "update_memory": UpdateArguments,
    "delete_memory": IdArguments,
}


def validate_arguments(operation: str, arguments: object) -> Arguments:
    model = ARGUMENT_MODELS.get(operation)
    if model is None:
        raise PublicToolError("unknown_tool")
    if (
        operation in ("add_memory", "update_memory")
        and isinstance(arguments, dict)
        and isinstance(arguments.get("text"), str)
        and len(arguments["text"]) > MAX_TEXT_LENGTH
    ):
        raise PublicToolError("text_too_long")
    try:
        return model.model_validate(arguments)
    except ValidationError:
        raise PublicToolError("invalid_arguments") from None


def error_result(error: PublicToolError) -> CallToolResult:
    return CallToolResult(isError=True, content=[TextContent(type="text", text=str(error))])


def success_result(payload: dict[str, object]) -> CallToolResult:
    return CallToolResult(
        isError=False,
        content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False, allow_nan=False))],
        structuredContent=payload,
    )


class MemoryEngine(Protocol):
    """仅暴露已核对的官方 Memory 方法，fake 只替代此边界。"""

    def add(self, messages: str, *, user_id: str, infer: bool) -> object: ...
    def search(self, query: str, *, filters: dict[str, str], top_k: int) -> object: ...
    def get_all(self, *, filters: dict[str, str], top_k: int) -> object: ...
    def get(self, memory_id: str) -> object: ...
    def update(self, memory_id: str, *, text: str) -> object: ...
    def delete(self, memory_id: str) -> object: ...


@dataclass(frozen=True)
class ReadyEngine:
    engine: MemoryEngine
    embedding_dimensions: int
    close: Callable[[], None]


def embedding_dimensions(payload: object) -> int:
    """从真实 /v1/embeddings 响应读取维度；拒绝空、非有限数和零向量。"""
    if not isinstance(payload, dict):
        raise ValueError("invalid embedding response")
    data = payload.get("data")
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        raise ValueError("expected exactly one embedding")
    vector = data[0].get("embedding")
    if not isinstance(vector, list) or not 1 <= len(vector) <= MAX_EMBEDDING_DIMENSIONS:
        raise ValueError("invalid embedding dimensions")
    if any(type(item) not in (int, float) or not math.isfinite(item) for item in vector):
        raise ValueError("invalid embedding values")
    if not any(item != 0 for item in vector):
        raise ValueError("zero embedding")
    return len(vector)


def probe_models(settings: dict | None = None) -> int:
    """固定无隐私探针；确认远端 Embedding 与 LLM API 可用。"""
    settings = settings or environment_models()
    chat, embed = settings['chat'], settings['embedding']
    if not all(x[k] for x in (chat, embed) for k in ('key', 'base', 'model')):
        raise ValueError("missing chat or embedding configuration")
    with httpx.Client(timeout=API_TIMEOUT_SECONDS, trust_env=False) as client:
        response = client.post(
            embed['base'] + '/embeddings',
            headers={'Authorization': 'Bearer ' + embed['key']},
            json={'model': embed['model'], 'input': PROBE_TEXT},
        )
        response.raise_for_status()
        dimensions = embedding_dimensions(response.json())

        response = client.post(
            chat['base'] + '/chat/completions',
            headers={'Authorization': 'Bearer ' + chat['key']},
            json={
                'model': chat['model'],
                "messages": [
                    {"role": "system", "content": "Return JSON with an empty facts list."},
                    {"role": "user", "content": "No personal information is present."},
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0,
                "max_tokens": WARMUP_OUTPUT_TOKENS,
            },
        )
        response.raise_for_status()
        choices = response.json().get("choices")
        content = choices[0].get("message", {}).get("content") if isinstance(choices, list) and choices else None
        if not isinstance(content, str) or not content.strip():
            raise ValueError("LLM readiness probe failed")
        return dimensions


def memory_config(dimensions: int, settings: dict | None = None) -> dict[str, object]:
    settings = settings or environment_models()
    if type(dimensions) is not int or not 1 <= dimensions <= MAX_EMBEDDING_DIMENSIONS:
        raise ValueError("invalid embedding dimensions")
    return {
        "version": "v1.1",
        "vector_store": {"provider": "qdrant", "config": {
            "collection_name": COLLECTION_NAME,
            "path": str(QDRANT_PATH),
            "embedding_model_dims": dimensions,
            "on_disk": True,
        }},
        "history_db_path": str(HISTORY_PATH),
        "custom_instructions": LLM_INSTRUCTIONS,
        "llm": {"provider": "openai", "config": {
            "model": settings['chat']['model'],
            "api_key": settings['chat']['key'],
            "openai_base_url": settings['chat']['base'],
            "temperature": 0.0,
            "max_tokens": MAX_LLM_OUTPUT_TOKENS,
        }},
        "embedder": {"provider": "openai", "config": {
            "model": settings['embedding']['model'],
            "api_key": settings['embedding']['key'],
            "openai_base_url": settings['embedding']['base'],
        }},
    }


def build_engine(settings: dict | None = None, dimensions: int | None = None) -> ReadyEngine:
    """只在主进程启动一次；不在每个 stateless MCP 请求的 lifespan 创建引擎。"""
    for distribution, expected in (("mem0ai", MEM0_VERSION), ("mcp", MCP_VERSION)):
        if version(distribution) != expected:
            raise RuntimeError("unsupported dependency version")
    settings = settings or configured_models()
    dimensions = dimensions or probe_models(settings)
    DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    from mem0 import Memory
    from mem0.configs.base import MemoryConfig

    # 导入后的第三方 logger 也必须受隐私日志策略约束。
    configure_private_logging()
    config = MemoryConfig(**memory_config(dimensions, settings))
    engine = Memory(config=config)

    def close() -> None:
        try:
            engine.db.close()
        finally:
            engine.vector_store.client.close()

    try:
        # Mem0 的 create_col 对已存在集合不会校验 dense 维度，必须显式检查。
        vectors = engine.vector_store.col_info().config.params.vectors
        dense = vectors.get("") if isinstance(vectors, dict) else vectors
        if getattr(dense, "size", None) != dimensions:
            raise RuntimeError("stored collection dimensions differ from actual embeddings")
    except Exception:
        close()
        raise
    return ReadyEngine(engine=engine, embedding_dimensions=dimensions, close=close)


class MemoryService:
    """一把锁覆盖每次引擎调用及 get→update/delete，避免嵌入式存储竞争。"""

    def __init__(self, factory: Callable[[], ReadyEngine] = build_engine):
        self._factory = factory
        self._lock = threading.Lock()
        self._resource: ReadyEngine | None = None
        self._last_operation_ok: bool | None = None
        self.settings = environment_models()
        self._configuration_lock = threading.Lock()

    def configure(self, data: dict) -> dict:
        with self._configuration_lock:
            settings = {name: providers.resolve(data.get(name), self.settings[name]) for name in providers.SLOTS}
            previous, requested = self.settings['embedding'], settings['embedding']
            changed = any(previous[key] != requested[key] for key in ('base', 'model'))
            if changed and QDRANT_PATH.exists() and self._resource is None:
                raise providers.ConfigurationError('embedding_locked')
            dimensions = probe_models(settings)
            with self._lock:
                resource = self._resource
                if resource is None:
                    candidate = build_engine(settings, dimensions)
                    try:
                        providers.persist(PROVIDER_FILE, settings)
                    except Exception:
                        candidate.close()
                        raise
                    self._resource = candidate
                else:
                    from mem0.configs.base import MemoryConfig
                    from mem0.utils.factory import EmbedderFactory, LlmFactory
                    engine = resource.engine
                    if resource.embedding_dimensions != dimensions or (changed and engine.vector_store.client.count(
                            engine.vector_store.collection_name, exact=True).count):
                        raise providers.ConfigurationError('embedding_locked')
                    config = MemoryConfig(**memory_config(dimensions, settings))
                    llm = LlmFactory.create(config.llm.provider, config.llm.config)
                    embed = EmbedderFactory.create(config.embedder.provider, config.embedder.config, config.vector_store.config)
                    providers.persist(PROVIDER_FILE, settings)
                    engine.config, engine.llm, engine.embedding_model = config, llm, embed
                self.settings = settings
            return providers.public(settings)

    def start(self) -> None:
        with self._lock:
            if self._resource is not None:
                return
            try:
                self._resource = self._factory()
            except Exception:
                log_event("engine_start_failed")
                raise PublicToolError("startup_failed") from None

    def close(self) -> None:
        with self._lock:
            resource, self._resource = self._resource, None
            if resource is not None:
                try:
                    resource.close()
                except Exception:
                    log_event("engine_close_failed")
                    raise PublicToolError("operation_failed") from None

    def manage_data(self, action: str, data: dict) -> Response:
        # A single engine owns embedded Qdrant. Read consistent snapshots under
        # the same lock as writes, then release it before streaming the file.
        with self._lock:
            if self._resource is None:
                return Response(status_code=503)
            engine = self._resource.engine
            if action == 'inventory':
                return JSONResponse(inventory.scan(engine.vector_store, USER_ID_PREFIX, NAMESPACE_PATTERN))
            if action == 'import':
                if not isinstance(data.get('records'), list) or type(data.get('preview')) is not bool:
                    return Response(status_code=400)
                return JSONResponse(transfer.ingest(engine, data['records'], data['preview'],
                                                     USER_ID_PREFIX, NAMESPACE_PATTERN))
            fmt = data['format']
            file = transfer.generate(engine.vector_store, set(data['namespaces']), fmt,
                                     set(data['fields']), data['labels'], USER_ID_PREFIX, NAMESPACE_PATTERN)
            file.seek(0, 2)
        return download(file, fmt)

    def export(self, selected: set[str], fmt: str) -> Response:
        with self._lock:
            if self._resource is None:
                return Response(status_code=503)
            file = snapshot(self._resource.engine.vector_store, selected, fmt, USER_ID_PREFIX, NAMESPACE_PATTERN)
        return download(file, fmt)

    def health(self) -> dict[str, object]:
        # 引擎繁忙时健康检查不等待长时间的 LLM 调用；只读取不可变的启动状态。
        resource = self._resource
        ready = resource is not None
        return {
            "app_version": APP_VERSION,
            "ready": ready,
            "engine": {"provider": "mem0", "version": MEM0_VERSION, "ready": ready},
            "llm": {"provider": self.settings['chat']['provider'], "model": self.settings['chat']['model'], "ready": ready},
            "embedding": {
                "provider": self.settings['embedding']['provider'], "model": self.settings['embedding']['model'], "ready": ready,
                "dimensions": resource.embedding_dimensions if resource else None,
            },
            "last_operation_ok": self._last_operation_ok,
            "readiness_scope": "startup_probes_and_collection_config",
        }

    @staticmethod
    def _owned(engine: MemoryEngine, memory_id: str, user_id: str) -> dict[str, object]:
        item = engine.get(memory_id)
        if not isinstance(item, dict) or item.get("user_id") != user_id:
            # 缺失与别的 namespace 完全相同，且绝不返回其他分组的内容。
            raise PublicToolError("not_found")
        if item.get("id") != memory_id:
            raise RuntimeError("engine returned an unexpected memory")
        return item

    @staticmethod
    def _public_item(item: dict[str, object]) -> dict[str, object]:
        # 不透传任意 metadata、prompt、hash、用户标识或底层调试字段。
        return {key: item[key] for key in ("id", "memory", "event", "score", "created_at", "updated_at")
                if key in item}

    def _results(self, value: object, user_id: str, *, require_owner: bool) -> list[dict[str, object]]:
        if not isinstance(value, dict) or not isinstance(value.get("results"), list):
            raise RuntimeError("unexpected engine result shape")
        results = value["results"]
        for item in results:
            if not isinstance(item, dict):
                raise RuntimeError("unexpected memory shape")
            # add 的事件结果没有 user_id；search/get_all 的结果必须带精确归属。
            if (require_owner or "user_id" in item) and item.get("user_id") != user_id:
                raise RuntimeError("unexpected result owner")
        return [self._public_item(item) for item in results]

    def execute(self, operation: str, arguments: object) -> dict[str, object]:
        args = validate_arguments(operation, arguments)
        user_id = USER_ID_PREFIX + args.namespace
        with self._lock:
            if self._resource is None:
                raise PublicToolError("not_ready")
            engine = self._resource.engine
            try:
                if operation == "add_memory" and isinstance(args, AddArguments):
                    value = engine.add(args.text, user_id=user_id, infer=args.infer)
                    payload = {"namespace": args.namespace,
                               "results": self._results(value, user_id, require_owner=False)}
                elif operation == "search_memories" and isinstance(args, SearchArguments):
                    value = engine.search(args.query, filters={"user_id": user_id}, top_k=args.limit)
                    payload = {"namespace": args.namespace,
                               "results": self._results(value, user_id, require_owner=True)[:args.limit]}
                elif operation == "list_memories" and isinstance(args, ListArguments):
                    value = engine.get_all(filters={"user_id": user_id}, top_k=args.limit)
                    payload = {"namespace": args.namespace,
                               "results": self._results(value, user_id, require_owner=True)[:args.limit]}
                elif isinstance(args, IdArguments):
                    item = self._owned(engine, args.memory_id, user_id)
                    if operation == "get_memory":
                        payload = {"namespace": args.namespace, "memory": self._public_item(item)}
                    elif operation == "update_memory" and isinstance(args, UpdateArguments):
                        engine.update(args.memory_id, text=args.text)
                        payload = {"namespace": args.namespace, "id": args.memory_id, "updated": True}
                    elif operation == "delete_memory":
                        engine.delete(args.memory_id)
                        payload = {"namespace": args.namespace, "id": args.memory_id, "deleted": True}
                    else:
                        raise RuntimeError("invalid operation mapping")
                else:
                    raise RuntimeError("invalid operation mapping")
                # 结果不可序列化也按工具错误处理，不让 SDK 回显原始输出。
                json.dumps(payload, ensure_ascii=False, allow_nan=False)
                self._last_operation_ok = True
                return payload
            except PublicToolError:
                raise
            except Exception:
                self._last_operation_ok = False
                log_event("engine_operation_failed", operation)
                raise PublicToolError("operation_failed") from None


class PrivateFastMCP(FastMCP):
    """先校验原始参数，避免 SDK 的 ValidationError 回显包含记忆的 input_value。"""

    async def call_tool(self, name: str, arguments: dict[str, object]) -> object:
        try:
            args = validate_arguments(name, arguments)
        except PublicToolError as error:
            return error_result(error)
        try:
            return await super().call_tool(name, args.model_dump())
        except Exception:
            # SDK 输出转换等非业务异常同样只返回固定消息。
            log_event("tool_dispatch_failed")
            return error_result(PublicToolError("operation_failed"))


def security_settings() -> TransportSecuritySettings:
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=list(ALLOWED_HOSTS),
        allowed_origins=list(ALLOWED_ORIGINS),
    )


def create_server(service: MemoryService) -> FastMCP:
    mcp = PrivateFastMCP(
        "MuseRecall",
        instructions="Omit namespace for your token default. Access depends on namespace permissions. Use infer=false for restricted writes.",
        host=HOST, port=PORT, streamable_http_path="/mcp", debug=False,
        json_response=True, stateless_http=True, log_level="ERROR",
        max_request_body_size=MAX_REQUEST_BYTES,
        transport_security=security_settings(),
    )
    configure_private_logging()

    async def dispatch(operation: str, args: dict[str, object]) -> CallToolResult:
        try:
            # 默认取消屏蔽保持到同步调用退出；客户端断连不会提前释放引擎锁。
            payload = await anyio.to_thread.run_sync(partial(service.execute, operation, args))
            return success_result(payload)
        except PublicToolError as error:
            return error_result(error)
        except Exception:
            log_event("tool_dispatch_failed")
            return error_result(PublicToolError("operation_failed"))

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False))
    async def add_memory(text: MemoryText, namespace: Namespace = DEFAULT_NAMESPACE,
                         infer: Infer = True) -> CallToolResult:
        """保存记忆。默认用本地模型提取事实并由 Mem0 去重；infer=false 原文保存。已有事实的替换和删除请用对应工具。"""
        return await dispatch("add_memory", {"text": text, "namespace": namespace, "infer": infer})

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def search_memories(query: SearchQuery, namespace: Namespace = DEFAULT_NAMESPACE,
                              limit: ResultLimit = 10) -> CallToolResult:
        """按语义查找指定分组的记忆，limit 范围 1–100。"""
        return await dispatch("search_memories", {"query": query, "namespace": namespace, "limit": limit})

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def list_memories(namespace: Namespace = DEFAULT_NAMESPACE,
                            limit: ResultLimit = 20) -> CallToolResult:
        """列出指定分组最多 limit 条记忆；此接口不代表完整导出或分页遍历。"""
        return await dispatch("list_memories", {"namespace": namespace, "limit": limit})

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def get_memory(memory_id: MemoryId, namespace: Namespace = DEFAULT_NAMESPACE) -> CallToolResult:
        """读取指定分组内的一条记忆，memory_id 为返回的 UUID。"""
        return await dispatch("get_memory", {"memory_id": memory_id, "namespace": namespace})

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False))
    async def update_memory(memory_id: MemoryId, text: MemoryText,
                            namespace: Namespace = DEFAULT_NAMESPACE) -> CallToolResult:
        """核实分组归属后替换单条记忆的文本。"""
        return await dispatch("update_memory", {"memory_id": memory_id, "text": text, "namespace": namespace})

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False))
    async def delete_memory(memory_id: MemoryId, namespace: Namespace = DEFAULT_NAMESPACE) -> CallToolResult:
        """核实分组归属后删除指定 UUID 的单条记忆，不提供批量清空。"""
        return await dispatch("delete_memory", {"memory_id": memory_id, "namespace": namespace})

    guard = TransportSecurityMiddleware(security_settings())

    @mcp.custom_route('/live', methods=['GET'])
    async def live(request: Request) -> Response:
        return Response(status_code=200)

    async def require_admin(request: Request) -> Response | None:
        rejected = await guard.validate_request(request)
        if rejected is not None:
            return rejected
        expected = os.getenv('MUSERECALL_ADMIN_SECRET', '')
        basic = b'Basic ' + base64.b64encode(('admin:' + expected).encode())
        if not expected or not hmac.compare_digest(request.headers.get('X-Admin', '').encode(), basic):
            return Response(status_code=401)
        return None

    @mcp.custom_route('/internal/providers', methods=['GET', 'POST'])
    async def provider_api(request: Request) -> Response:
        if (rejected := await require_admin(request)) is not None:
            return rejected
        if request.method == 'GET':
            return JSONResponse(providers.public(service.settings))
        try:
            data = await request.json()
            if not isinstance(data, dict):
                raise providers.ConfigurationError('invalid_input')
            if data.get('action') == 'list' and data.get('slot') in providers.SLOTS:
                def load() -> list[str]:
                    return providers.catalog(providers.resolve(data, service.settings[data['slot']], listing=True))
                return JSONResponse({'models': await anyio.to_thread.run_sync(load)})
            if data.get('action') == 'save':
                return JSONResponse(await anyio.to_thread.run_sync(service.configure, data))
            raise providers.ConfigurationError('invalid_input')
        except providers.ConfigurationError as exc:
            return JSONResponse({'error': str(exc)}, status_code=400)
        except Exception as exc:
            log_event('provider_request_failed', type(exc).__name__)
            return JSONResponse({'error': 'provider_failed'}, status_code=502)

    @mcp.custom_route('/internal/data/{action}', methods=['POST'])
    async def data_api(request: Request) -> Response:
        if (rejected := await require_admin(request)) is not None:
            return rejected
        action = request.path_params['action']
        if action not in {'inventory', 'import', 'generate'}:
            return Response(status_code=404)
        try:
            data = await request.json()
            if not isinstance(data, dict):
                return Response(status_code=400)
            if action == 'generate' and data.get('format') not in FORMATS:
                return Response(status_code=400)
            return await anyio.to_thread.run_sync(service.manage_data, action, data)
        except (ValueError, KeyError, TypeError) as exc:
            log_event('data_input_error', type(exc).__name__)
            return JSONResponse({'error': 'invalid_data'}, status_code=400)
        except Exception as exc:
            log_event('data_operation_failed', type(exc).__name__)
            return JSONResponse({'error': 'data_failed'}, status_code=502)

    @mcp.custom_route('/internal/export', methods=['GET'])
    async def export(request: Request) -> Response:
        rejected = await require_admin(request)
        if rejected is not None:
            return rejected
        query = request.query_params
        names = set(query.getlist('namespace'))
        fmt = query.get('format', 'json')
        if (fmt not in {'json', 'jsonl', 'md'} or any(not re.fullmatch(NAMESPACE_PATTERN, n) for n in names)
                or set(query) - {'namespace', 'format', 'all'}
                or ('all' in query and query.get('all') != '1')
                or bool(names) == ('all' in query)):
            return Response(status_code=400)
        return await anyio.to_thread.run_sync(service.export, names, fmt)

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> Response:
        # SDK 的 transport guard 只包 /mcp，自定义健康路由也应用同一精确白名单。
        rejected = await guard.validate_request(request)
        if rejected is not None:
            return rejected
        payload = service.health()
        return JSONResponse(payload, status_code=200 if payload["ready"] else 503,
                            headers={"X-App-Version": APP_VERSION, "Cache-Control": "no-store"})

    return mcp


def main() -> int:
    configure_private_logging()
    service = MemoryService()
    exit_code = 0
    try:
        service.settings = configured_models()
        if all(slot['base'] and slot['model'] and slot['key'] for slot in service.settings.values()):
            try:
                service.start()
            except PublicToolError:
                log_event('waiting_for_valid_provider_config')
        mcp = create_server(service)
        mcp.run(transport="streamable-http")
    except KeyboardInterrupt:
        pass
    except Exception:
        log_event("server_failed")
        exit_code = 1
    finally:
        try:
            service.close()
        except PublicToolError:
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
