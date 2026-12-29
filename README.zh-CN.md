# MuseRecall

[English](README.md) · **简体中文** · [首次启动](#首次启动) · [客户端接入](#客户端授权和导出) · [安全说明](SECURITY.md)

**为 AI 助手提供可自托管的长期记忆。** 由 [some.im](https://some.im) 维护。

在 Claude Code 里保存一条项目决策，换到 Codex 或 WillDeep 后也能找回来。MuseRecall 通过 [模型上下文协议（MCP）](https://modelcontextprotocol.io/) 和 Web 管理台访问同一个记忆库。你可以按分组决定每个客户端能读取、新增、修改或删除哪些记忆。

- **按需共享。** 让两个客户端共享 `work` 分组，只允许其中一个访问 `personal`。
- **随时核对。** 在中英文管理台搜索、编辑和删除记忆，按分组或整库导出。
- **自主选择模型。** 聊天和向量模型可以使用不同的服务商。Mem0 和嵌入式 Qdrant 在自己的机器上运行。

MuseRecall 只保存你或客户端提交的内容，不会自动扫描历史聊天记录。使用远程模型时，提炼记忆和生成向量所需的文本可能会发送给模型服务商。每个实例面向一位受信任的管理员。

![使用合成数据的管理台概览](docs/overview.jpg)

[权限指南](docs/access-control.md) · [路线图](ROADMAP.md) · [架构](ARCHITECTURE.md) · [更新记录](CHANGELOG.md)

[手机模型设置截图](docs/models-mobile.jpg) · [备份恢复和 Linux 部署](docs/operations.md) · [模型密钥加密](docs/provider-keys.md)

## 首次启动

准备 Git、Docker 和 Docker Compose v2.17 或更高版本。首次安装先下载源码。

```bash
git clone https://github.com/niuwoai/mem0-mcp.git
```

```bash
cd mem0-mcp
```

在仓库根目录创建配置文件。若已有 `.env`，请保留并检查原配置。

```bash
cp -n .env.example .env
```

用密码管理器生成至少 20 位的随机密码，填入 `.env` 中的 `MUSERECALL_ADMIN_SECRET`。首次启动可留空所有模型选项。限制文件权限。

```bash
chmod 600 .env
```

```bash
docker compose up -d --build --wait
```

访问 <http://127.0.0.1:18765>，用户名 `admin`，密码使用刚设置的管理员密码。远程部署请设置 `MUSERECALL_URL` 为完整 HTTPS 源地址，反代保留 Host、Authorization 和 Origin，关闭请求体日志。仅代理网关，严禁公开内部端口 8765。

## 选择模型

1. 打开「模型设置」。分别为聊天和向量选择服务商，两者可使用不同地址和密钥。支持 OpenAI、OpenRouter、Ollama 和自定义 OpenAI 兼容服务。DeepSeek 预设只用于聊天。
2. 填写 API Base（包括服务需要的 `/v1` 等路径）和 API Key，点击「拉取模型列表」。服务端请求该地址下的 `/models`，从列表选取模型，或直接填写模型 ID。返回列表可能包含其他用途的模型。
3. 保存时会发送固定测试内容，要求聊天模型支持 JSON 输出，向量模型支持 `/embeddings`。验证失败保留旧配置。相同服务商和地址可留空沿用原密钥，变更后需要重新输入。界面保存的配置优先于环境变量。

本地 Ollama 可在 `.env` 配置 `MUSERECALL_LOCAL_BASES=http://host.docker.internal:11434/v1`，重新创建容器，然后在界面选择相同地址。服务必须允许容器访问。多个可信地址用逗号分隔。无认证的 Ollama 可留空密钥。公网默认要求 HTTPS。

## 客户端授权和导出

进入「访问令牌」，设置名称、备注、有效期和默认 Namespace。然后在「接入指南」选择对应令牌查看客户端配置。每个分组单独指定角色。未授权的分组会被拒绝，省略分组时使用该令牌的默认值。

| 角色 | 允许操作 |
| --- | --- |
| `search` | 仅搜索 |
| `read` | 获取、列出、搜索 |
| `append` | 仅追加，关闭 AI 提炼 |
| `write` | 读取、搜索、追加和修改，追加时关闭 AI 提炼 |
| `full` | 六个记忆工具，允许删除和 AI 提炼 |
| 自定义 | 独立选择获取、列出、搜索、追加、修改、删除、导出 |

预设均不包括导出权限。全部分组规则包含未来分组。可随时修改令牌的名称、备注、期限和授权，或停用、恢复、轮换和撤销。审计页面可按动作筛选并翻页。

**完整令牌只显示一次。** 立即保存到密码管理器，再复制对应客户端的安装命令。支持 Codex、WillDeep 和 Claude Code。使用环境变量的客户端在后续启动时也需要 `MEM0_MCP_TOKEN`。遗失时签发新令牌并撤销旧令牌。管理员密码和 MCP 令牌不可混用。

### 试一次跨客户端记忆

创建 `work` 分组，给第一个客户端 `write` 权限，给第二个客户端 `read` 权限，把两者的默认分组都设为 `work`。让第一个客户端调用 `add_memory`，设置 `infer=false`，保存“合并前用 pytest 运行 API 测试”。然后让第二个客户端调用 `search_memories`，查找合并前的测试命令。你也可以在管理台核对这条记忆。

| 用途 | MCP 工具 |
| --- | --- |
| 写入一条新记忆 | `add_memory` |
| 语义检索或浏览分组 | `search_memories`、`list_memories` |
| 按 ID 读取、修改或删除 | `get_memory`、`update_memory`、`delete_memory` |

### 导入和导出

管理员在「导出中心」勾选全部或指定分组，选择 JSON、JSONL、Markdown、CSV 或 ZIP。可选时间、ID、白名单元数据和向量。任务文件保存 24 小时。导出文件含记忆原文，请妥善保管。使用「导入记忆」预览 JSON 或 JSONL 后再确认写入。详细限制见[导入导出说明](docs/transfer.md)。

## 升级、故障处理和回滚

- 容器健康只说明进程运行。检查登录后的 `/api/status` 中 `ready`。若为 false，核对模型、服务地址、网络和授权。列表不可用时可手填 ID。保存会实际调用服务，可能计费。
- 已有记忆时禁止更改向量模型或地址，即使维度相同。向量维度变化也会被拒绝。迁移需在独立新库重新生成向量。可用 JSONL 断点迁移工具，保留原库直到完成核验。
- 旧版单一令牌不会自动迁移。升级前停写，备份旧程序、环境、凭据和完整存储，在独立副本核验数据和向量配置。重新签发分组令牌，逐个验证客户端后再切流。`deploy/recall/operations.py` 支持双卷离线备份、校验和恢复。`--legacy` 仅用于旧版单库布局，详见[运维指南](docs/operations.md)。
- Compose 完整备份要先停止两个服务，离线备份 `access`、`memory` 两个卷、环境配置与对应镜像，保留至少三版并在独立项目演练恢复。导出默认不含向量，即使勾选向量也不含历史、令牌表和模型配置，无法提供完整恢复。回滚时停写、保留现状、切回已验证的配套卷副本和旧镜像，再检查登录、版本、记忆查询与 MCP 工具发现。不要删除卷或自动降级数据库。

本地开发及测试命令见 [英文说明](README.md#development)。网关加载 `console/dist` 构建产物，旧版 HTML 页面已停用。联调需要 Ruby。浏览器验收需要 Google Chrome，在构建完成且本机 18765 端口空闲时运行 `node gateway/browser-check.cjs`。它会启动临时演示服务，分别在桌面和手机视口验证十个页面。运行 pytest 时设置 `RECALL_REPORT_DIR=reports` 可保留 HTTP 验收报告 `acceptance.json` 和 `acceptance.md`。项目使用 [Apache-2.0](LICENSE)，依赖许可见 [第三方声明](THIRD_PARTY_NOTICES)。
