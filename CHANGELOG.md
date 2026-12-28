# 更新记录

## 0.3.0-rc1 · 管理网关

- 统一 MCP 地址和密钥框的外观，收起面板时重新遮挡密钥。
- 支持直接复制 Codex、WillDeep、Claude Code 的 Bash 和 Zsh 安装命令。命令通过 MEM0_MCP_TOKEN 或终端隐藏输入获取密钥。
- 保留 JSON、TOML 和 curl 片段，增加剪贴板失败提示。
- 首次纳入 Git 管理，远程冒烟测试改用 MEM0_SMOKE_SSH_HOST 指定主机。
