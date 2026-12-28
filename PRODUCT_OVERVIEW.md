# Mem0 MCP · 0.3.0-rc1

面向个人记忆管理的 MCP 服务和中文 Web 管理台。支持按 namespace 管理、搜索和维护记忆，并提供 Codex、WillDeep、Claude Code 的安装命令和手动配置片段。

管理台沿用蓝白配色，地址栏和密钥栏等高，窄屏下安装按钮单列排列。密钥默认遮挡，安装命令通过终端读取凭据。

验收包括网关及上游健康、管理接口登录保护、MCP 鉴权和工具发现。运行 `node --test gateway/install.test.cjs` 可使用模拟客户端验证 Bash 和 Zsh 下的安装命令。远程冒烟测试通过 `MEM0_SMOKE_SSH_HOST` 指定可信 SSH 目标，仅对可信网关地址执行。
