# MuseRecall 产品路线图

2026-12-28 建立。MuseRecall 为个人与团队提供自托管的跨 AI 客户端长期记忆服务，底层使用 Mem0。已上线基线为 0.3.0-rc1，0.4.0-rc1 为开发基线，本轮合并为 0.5.0-rc2 本地候选。勾选表示已有实现和对应验证依据，不表示已上线。部分验收项拆分列出。

## 已有基线

- [x] 六个 MCP 工具、按分组授权、默认分组、永久或自定义有效期、备注、撤销、随机密钥仅创建时显示，数据库仅保留摘要和前缀。见 gateway/test_access.py。
- [x] 管理员与 Bearer 分离。Codex、Claude Code、WillDeep 安装命令支持 Bash 和 Zsh。见 gateway/install.test.cjs。
- [x] 服务端分页导出全部、单个和多个分组，JSON、JSONL、Markdown 超过 256 条不遗漏。见 mcp-server/test_public.py。
- [x] 管理台独立选择聊天和向量 Provider、API Base、Key、模型。按需拉取列表，允许手填，验证后保存，聊天热切换，向量兼容保护。见 mcp-server/test_roundtrip.py，外部服务使用模拟数据。
- [x] Docker Compose 双容器非 root 隔离启动、管理员登录、版本检查、依赖锁、Apache-2.0 和中英文安装文档。

## P0 · 1 服务端 Namespace 目录

- [x] N1 建立带迁移的目录，标识不可改，名称、备注、创建与更新时间持久化。空分组保存在服务端，跨浏览器共享。
- [x] N2 从现有向量库分页扫描，自动发现历史和其他客户端写入的分组。重复扫描保留自定义字段，统计数量、最近更新时间及授权令牌，过滤异源数据。引擎离线时数量未知。
- [x] N3 独立管理页支持查看记忆、编辑、单独导出、归档、恢复。归档阻止客户端访问，管理员仍可导出。删除需归档、确认为空、移除显式授权并二次确认。删除后标识不可复用。

验证见 gateway/test_directory.py、gateway/test_management.py 和 mcp-server/test_inventory.py。浏览器验证仅填标识创建分组后刷新，显示名沿用标识，记忆数为零。

## P0 · 2 权限和 Token 生命周期

- [x] T1 按分组独立设置 read/list/search/add/update/delete/export。支持只搜索、只读、只追加、读写、完全访问、自定义。导出需明确授权。仅追加禁止 AI 提炼。
- [x] T2 支持指定分组和包含未来分组的全部授权，精确规则优先，明确默认分组。每次请求在服务端验证，拒绝越权、批量绕过、过期或撤销凭据。兼容旧四角色，不自动扩大旧授权。
- [x] T3 可编辑名称、备注、权限、默认分组和期限，提供 7/30/90 天、1 年、永久、自定义，支持禁用、启用、撤销、密钥轮换。轮换后旧值无法发起新请求，新值仅展示一次。
- [x] T4 展示有效、即将到期、已过期、已禁用、已撤销、最后使用时间和调用次数。统计不含凭据、正文或搜索词。

验证见 gateway/test_permissions.py、gateway/test_management.py 和 console/src/core.test.tsx。权限存入 scopes JSON，SQLite user_version 跟踪迁移。详见[权限指南](docs/access-control.md)。

## P0 · 3 管理台与 API

- [x] U1 React、严格 TypeScript、Vite 和 FastAPI 管理接口，保留 MCP 协议及原认证边界。十页导航、运行状态、概览统计、记忆增删改查和经过清理的 Markdown 渲染。
- [x] U2 系统设置保留各模型配置和失败回退。桌面验证拉取与选择模型，375 像素宽度下检查十页布局。
- [x] U2b 两个 Chrome 视口十页交互验收通过。按页面适用状态验证加载、空态、错误、权限拒绝、成功反馈和原生确认框，含归档、取消与恢复。见 gateway/browser-check.cjs 及[验收记录](docs/acceptance.md)。
- [x] U3 独立接入指南联动 Token 权限和到期信息。提供三客户端命令、Cursor、JSON、TOML、curl。已有 Token 不回显明文。
- [x] U4 中英文资源、切换持久化、日期及数字本地化，默认简体中文，缺失回退中文。首版不做 RTL。

验证见 console/src/core.test.tsx、gateway/install.test.cjs 和 mcp-server/test_public.py。界面演示使用 gateway/preview_console.py 的合成数据，仅限本机。

## P0 · 4 导出和审计

- [x] E1 列表多选和预计数量，字段可选 ID、创建及更新时间、安全白名单 Metadata、默认关闭的向量。分组 JSON 带格式版本、显示名，Markdown 按分组和日期归类。保留原接口兼容性。
- [x] E2 后台任务持久化、进度、失败重试、隔离下载、过期清理。下载使用文件流，扫描阶段进度不按记录实时更新，传输阶段按字节计算。任务和下载仅限管理员。Bearer 仅可同步导出指定范围，每次重验权限。
- [x] A1 管理操作、授权失败及工具使用审计，支持分页筛选。禁止记录密钥、提示词、记忆内容及请求体。

验证见 gateway/test_export_queue.py、gateway/test_management.py 和 mcp-server/test_transfer.py。

## P1 · 5 数据和运维

- [x] D1 CSV 防公式注入，ZIP 含清单和每个分组的 JSON、Markdown，路径安全，支持空组。
- [x] D2 JSON/JSONL 导入校验和预览，同分组相同正文去重，分批限流。独立库 JSONL 重建工具支持断点续传，核对条数与内容后人工切换，保留源库。导入重新生成 ID 和向量，不恢复原时间、历史及元数据。见[数据说明](docs/transfer.md)。
- [x] D3 备份与恢复页面提供离线操作指引。双卷快照包含向量库、历史、目录和权限配置。隔离恢复核对记忆数、授权和模型配置，禁止在线覆盖原库。旧单令牌布局有合成数据测试。
- [x] D3b 在独立 Linux 私有网络安装并运行 systemd 临时单元。使用旧单令牌版本写入合成数据，完成离线升级、重新签发、客户端切换和回滚。未在宿主机安装永久服务或测试开机自启。
- [x] D4 模型配置静态加密、外置主密钥、旧明文迁移与轮换恢复说明。见[密钥管理](docs/provider-keys.md)。
- [x] D4b 真实本地 Ollama 联调通过，含拉取模型列表、聊天探针、384 维向量、记忆读写与搜索、跨分组隔离、加密配置重启。
- [ ] D4c 使用获授权的独立云端测试账号核验外部服务商，不使用生产密钥。

隔离回归见 mcp-server/test_roundtrip.py、mcp-server/test_encryption.py 和 deploy/recall/test_operations.py。Linux 演练和真实模型验证的环境与限制见[验收记录](docs/acceptance.md)。

## 发布门槛

- [x] R1 品牌 Logo、Powered by Mem0、真实界面截图、合成数据演示及双语说明。
- [x] R1b 已生成两份镜像和前端 CycloneDX SBOM，补充生产依赖声明。复核本地 Git 历史、身份、私有地址、截图元数据及无历史源码候选包。原 Git 历史含私有信息，禁止直接公开原仓库。
- [ ] R1c 按[公开发布清单](docs/public-release.md)复核再分发及源码义务、品牌授权、远程日志与附件。正式快照须从经审核的固定提交生成。
- [x] R2 本地通过 279 项 pytest（含 Ruby 的 11 项 HTTP 断言）、14 项 Vitest、6 项安装命令测试、前端 lint、生产构建和版本检查。Compose 空库两容器健康，网关返回 0.5.0-rc2，匿名管理请求 401，管理员访问首页、状态和模型接口均为 200，未配置时 ready=false。
- [x] R2b 本地候选完成旧数据升级与回滚，生成无历史源码包和 SHA-256 清单。CI 已增加 Chrome 双视口和双容器启动验证，工作流通过 actionlint。
- [ ] R2c 推送获授权的候选分支后，核对远端 CI 与正式发布包。
- [ ] R3 仓库更名、推送、合并、发布标签、公开仓库和部署分别取得授权后执行。未确认前保持私有，生产服务和原始数据保持不变。
