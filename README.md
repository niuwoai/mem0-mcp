# MuseRecall

**English** · [简体中文](README.zh-CN.md) · [Quick start](#quick-start) · [Connect clients](#connect-clients) · [Security](SECURITY.md)

**Self-hosted long-term memory for AI assistants.** Maintained by [some.im](https://some.im).

Save a project decision in Claude Code and retrieve it later in Codex or WillDeep. MuseRecall exposes one memory store through the [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) and a web console. You decide which clients can read, add, edit or delete memories in each namespace.

- **Share selected context.** Give two clients access to `work` and keep `personal` private to one of them.
- **Review what was saved.** Search, edit and delete memories in English or Simplified Chinese. Export one namespace or the entire library.
- **Choose your models.** Configure chat and embedding providers separately. Mem0 and embedded Qdrant run on your own machine.

MuseRecall stores what you or your clients submit. It does not scan chat histories. Remote model providers may receive text for inference and embeddings. Each instance is designed for one trusted administrator.

![Console overview with synthetic data](docs/overview.jpg)

[Roadmap](ROADMAP.md) · [Architecture](ARCHITECTURE.md) · [Changes](CHANGELOG.md)

[Mobile model settings](docs/models-mobile.jpg) · [Access control](docs/access-control.md) · [Linux and backups](docs/operations.md) · [Provider encryption](docs/provider-keys.md)

## Quick start

Install Git, Docker and Docker Compose v2.17 or later. For a fresh checkout, run the following commands.

```bash
git clone https://github.com/niuwoai/mem0-mcp.git
```

```bash
cd mem0-mcp
```

Create the settings file in the repository root. If `.env` already exists, keep it and review its settings.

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

Open **Model settings**. Choose chat and embedding providers independently. Presets include OpenAI, OpenRouter, Ollama and DeepSeek (chat only). Custom endpoints must implement the OpenAI-compatible API.

Enter each API Base including its version path and API key. Click **Fetch models** to request `/models`. Select the appropriate ID or enter one manually if discovery is unavailable. Saving tests `/chat/completions` with JSON output and `/embeddings` with fixed samples. Your provider may charge for these calls. Check `ready` at the authenticated `/api/status` endpoint if the process is healthy but memory calls fail.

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

### Try a shared memory

Create a `work` namespace. Give one client `write` access and a second client `read` access. Set `work` as the default for both. Ask the first client to use `add_memory` with `infer=false` to save “Run the API tests with pytest before merging.” In the second client, ask `search_memories` for the pre-merge test command. Check the result in the console.

| Task | MCP tools |
| --- | --- |
| Save a new memory | `add_memory` |
| Find related memories or browse a namespace | `search_memories`, `list_memories` |
| Read, correct or remove an entry by ID | `get_memory`, `update_memory`, `delete_memory` |

## Export and upgrades

Use **Exports** to select all or individual namespaces and generate JSON, JSONL, Markdown, CSV or ZIP. Optional fields include timestamps, IDs, allowlisted metadata and vectors. Completed files expire after 24 hours. Keep downloaded files private. History, credentials and access records require an offline backup.

Use **Import** to preview JSON or JSONL, then confirm. Records are deduplicated by namespace and exact text. New IDs and embeddings are generated. Original timestamps and metadata are not restored. A populated store locks the embedding endpoint and model, even for equal dimensions. For an isolated empty target, `mcp-server/reindex.py` supports resumable JSONL migration and content verification. See [data transfer](docs/transfer.md).

Before upgrades stop writes and both containers, archive both `access` and `memory` volumes offline with matching images and settings, and test recovery in an isolated project. Keep at least three versions. For rollback preserve the failed state and restore matching snapshots and images together. Verify login, readiness, tool discovery and a known query before switching traffic. Legacy single tokens need replacement. See the [operations guide](docs/operations.md) for `deploy/recall/operations.py` backup, verification and restore procedures. The `--legacy` option is for older single-store installations.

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
