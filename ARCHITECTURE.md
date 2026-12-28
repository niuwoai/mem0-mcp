# Mem0 MCP 架构 · 0.3.0-rc1

此版本号对应管理网关和 Web 管理台，独立的 MCP 服务保留自身版本。

- 浏览器经反向代理登录后访问 `gateway/web_ui.html` 与网关管理接口。`/api/mcp-info` 返回密钥，必须由反向代理限制访问。网关仅监听回环地址，重启时加载页面。
- MCP 客户端通过 Streamable HTTP 访问 `/mcp`，网关校验 Bearer 凭据后转发至 `mcp-server/server.py`。`stdio_bridge.py` 提供标准输入输出适配。
- 服务使用 Mem0 管理记忆。运行数据、模型配置、密钥和备份独立于源码保存。namespace 用于分组，不提供用户授权隔离。
- 发布时同步校验网关、页面与更新记录的版本。重启前备份旧文件，重启后检查 `/health`、`/api/status` 和 MCP 工具发现。失败时恢复旧文件并重启。
