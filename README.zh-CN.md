# MuseRecall

[English](README.md) · [路线图与验收](ROADMAP.md) · [权限指南](docs/access-control.md) · [架构](ARCHITECTURE.md) · [安全说明](SECURITY.md) · [更新记录](CHANGELOG.md)

自托管的 AI 长期记忆服务。通过中英文管理台维护记忆、配置模型和分配权限。多个 MCP 客户端可共享指定分组，也可各自使用独立分组。底层使用 Mem0 和嵌入式 Qdrant。

![使用合成数据的管理台概览](docs/overview.jpg)

[手机模型设置截图](docs/models-mobile.jpg) · [备份恢复和 Linux 部署](docs/operations.md) · [模型密钥加密](docs/provider-keys.md)

## 首次启动

需要 Docker 和 Compose v2。在项目根目录运行以下命令。若已有 `.env`，直接编辑原文件并保留原配置。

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

管理员在「导出中心」勾选全部或指定分组，选择 JSON、JSONL、Markdown、CSV 或 ZIP。可选时间、ID、白名单元数据和向量。任务文件保存 24 小时。导出文件含记忆原文，请妥善保管。使用「导入记忆」预览 JSON 或 JSONL 后再确认写入。详细限制见[导入导出说明](docs/transfer.md)。

## 升级、故障处理和回滚

- 容器健康只说明进程运行。检查登录后的 `/api/status` 中 `ready`。若为 false，核对模型、服务地址、网络和授权。列表不可用时可手填 ID。保存会实际调用服务，可能计费。
- 已有记忆时禁止更改向量模型或地址，即使维度相同。向量维度变化也会被拒绝。迁移需在独立新库重新生成向量。可用 JSONL 断点迁移工具，保留原库直到完成核验。
- 旧版单一令牌不会自动迁移。升级前停写，备份旧程序、环境、凭据和完整存储，在独立副本核验数据和向量配置。重新签发分组令牌，逐个验证客户端后再切流。旧版 systemd 辅助脚本仅适用于原目录布局，不用于 Compose。
- Compose 完整备份要先停止两个服务，离线备份 `access`、`memory` 两个卷、环境配置与对应镜像，保留至少三版并在独立项目演练恢复。导出默认不含向量，即使勾选向量也不含历史、令牌表和模型配置，无法提供完整恢复。回滚时停写、保留现状、切回已验证的配套卷副本和旧镜像，再检查登录、版本、记忆查询与 MCP 工具发现。不要删除卷或自动降级数据库。

本地开发及测试命令见 [英文说明](README.md#development)。网关加载 `console/dist` 构建产物，旧版 HTML 页面已停用。联调需要 Ruby。浏览器验收需要 Google Chrome，在构建完成且本机 18765 端口空闲时运行 `node gateway/browser-check.cjs`。它会启动临时演示服务，分别在桌面和手机视口验证十个页面。运行 pytest 时设置 `RECALL_REPORT_DIR=reports` 可保留 HTTP 验收报告 `acceptance.json` 和 `acceptance.md`。项目使用 [Apache-2.0](LICENSE)，依赖许可见 [第三方声明](THIRD_PARTY_NOTICES)。
