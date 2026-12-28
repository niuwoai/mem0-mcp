# MuseRecall

[简体中文](README.zh-CN.md) · [Roadmap](ROADMAP.md) · [Architecture](ARCHITECTURE.md) · [Security](SECURITY.md) · [Changes](CHANGELOG.md)

MuseRecall gives MCP clients a shared, self-hosted memory store backed by Mem0 and embedded Qdrant. Use the English or Simplified Chinese web console to search and edit memories, connect models, grant access and export data. Designed for one trusted administrator per instance.

![Console overview with synthetic data](docs/overview.jpg)

[Mobile model settings](docs/models-mobile.jpg) · [Access control](docs/access-control.md) · [Linux and backups](docs/operations.md) · [Provider encryption](docs/provider-keys.md)

## Quick start

From the repository root with Docker and Compose v2, create a local settings file. Preserve any existing file.

```bash
cp -n .env.example .env
```

```bash
chmod 600 .env
```

Set `MUSERECALL_ADMIN_SECRET` to a random secret of at least 20 characters. Model settings can stay empty.

```bash
docker compose up -d --build --wait
```

Open <http://127.0.0.1:18765> as `admin` with that secret. For remote access use a TLS reverse proxy, preserve Host, Authorization and Origin, and set `MUSERECALL_URL` to the exact HTTPS origin. Keep internal port 8765 private.

## Configure models

Open **模型设置**. Choose chat and embedding providers independently. Presets include OpenAI, OpenRouter, Ollama and DeepSeek (chat only). Custom endpoints must implement the OpenAI-compatible API.

Enter each API Base including its version path and API key. Click **拉取模型列表** to request `/models`. Select the appropriate ID or enter one manually if discovery is unavailable. Saving probes `/chat/completions` with JSON output and `/embeddings` with fixed samples. Check `ready` at the authenticated `/api/status` endpoint if the process is healthy but memory calls fail.

For a trusted host Ollama endpoint, set `MUSERECALL_LOCAL_BASES=http://host.docker.internal:11434/v1` before starting and enter that exact base in the console. Make sure the container can reach Ollama. Separate trusted local bases with commas. Public endpoints require HTTPS. Saved settings take precedence over environment defaults. A blank key reuses a saved key only for the same provider and base.

## Connect clients

Open **Access tokens** (访问令牌) and create a token per client. Use **Connect** (接入指南) for setup snippets. Add an optional note and expiry, assign roles by namespace and choose a default. Omitted namespaces use that default. Explicit unauthorized namespaces are rejected.

| Role | Operations |
| --- | --- |
| `search` | Search only |
| `read` | Get, list, search |
| `append` | Add only, inference disabled |
| `write` | Read, add and update, inference disabled on add |
| `full` | All six memory tools including deletion and optional AI inference |
| Custom | Any combination of get, list, search, add, update, delete and export |

No preset includes bulk export. Grant it explicitly per namespace. Wildcard access includes future namespaces. Assign it carefully. Edit, suspend, re-enable, rotate or revoke tokens in **Access tokens**. Rotation invalidates the previous secret for new requests. Audit events omit request bodies.

Save the token immediately. It is shown once. Copy the Codex, WillDeep or Claude Code command from the console. Clients that reference `MEM0_MCP_TOKEN` need it at launch. Streamable HTTP uses `/mcp` with Bearer authentication. The optional `mcp-server/stdio_bridge.py` reads the same token and gateway origin. Replace a lost token and revoke the old one.

## Export and upgrades

Use **Exports** to select all or individual namespaces and generate JSON, JSONL, Markdown, CSV or ZIP. Optional fields include timestamps, IDs, allowlisted metadata and vectors. Completed files expire after 24 hours. Keep downloaded files private. History, credentials and access records require an offline backup.

Use **Import** to preview JSON or JSONL, then confirm. Records are deduplicated by namespace and exact text. New IDs and embeddings are generated. Original timestamps and metadata are not restored. A populated store locks the embedding endpoint and model, even for equal dimensions. For an isolated empty target, `mcp-server/reindex.py` supports resumable JSONL migration and content verification. See [data transfer](docs/transfer.md).

Before upgrades stop writes and both containers, archive both `access` and `memory` volumes offline with matching images and settings, and test recovery in an isolated project. Keep at least three versions. For rollback preserve the failed state and restore matching snapshots and images together. Verify login, readiness, tool discovery and a known query before switching traffic. Legacy single tokens need replacement. The systemd backup helpers target the legacy filesystem layout only.

## Development

Use Python 3.11, Ruby, Node 22, Yarn Classic, Bash, Zsh and Google Chrome. The integration test uses temporary storage and a local model fixture. Set `RECALL_REPORT_DIR=reports` when running pytest to retain the Ruby HTTP checks in `reports/acceptance.json` and `reports/acceptance.md`. The gateway serves the new `console/dist` build. The legacy HTML interface is no longer served.

```bash
python3.11 -m venv .venv
```

```bash
.venv/bin/python -m pip install -r mcp-server/requirements-test.lock
```

```bash
yarn --cwd console install --frozen-lockfile --ignore-scripts
```

```bash
yarn --cwd console build
```

```bash
.venv/bin/python -m pytest -q
```

```bash
node --test gateway/install.test.cjs
```

Run the desktop and mobile checks with port 18765 free. The runner starts its own temporary fixture and uses synthetic data.

```bash
node gateway/browser-check.cjs
```

With `MEM0_MCP_TOKEN` set for the local gateway, verify MCP tool discovery.

```bash
.venv/bin/python gateway/smoke.py http://127.0.0.1:18765/mcp
```

[Apache-2.0](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES)
