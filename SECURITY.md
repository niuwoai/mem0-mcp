# Security and privacy

Use a trusted administrator and an isolated deployment. Only expose the gateway through HTTPS outside loopback. Restrict the console to trusted networks, rate-limit authentication and avoid logging request bodies, Authorization, X-Admin or model responses. The internal MCP engine trusts local processes. Never expose port 8765 or share its network namespace with untrusted code.

MCP clients receive scoped bearer tokens. The gateway stores a digest and identification prefix. Revoke lost tokens and issue replacements. Protect client configuration, shell environments and clipboard contents. Some clients store expanded authorization headers locally. Admin credentials grant access to every namespace and provider configuration.

Provider credentials must be recoverable. Use an external `MUSERECALL_PROVIDER_KEY` stored separately from the encrypted provider file. If using a locally generated key, anyone with both the key and configuration can decrypt them. Use encrypted storage and protected backups. See [provider key management](docs/provider-keys.md). Anyone with Docker administration access can inspect environment variables. Rotate exposed credentials at their source. Never commit local settings, volumes, exports or logs.

Selecting a provider authorizes outbound requests. Discovery transmits credentials to the chosen service. Validation sends fixed samples and may incur charges. Embedding requests can contain full memories and search queries even with inference disabled. Inference may send text and existing memories to a chat provider. Review provider retention policies. Only allow trusted endpoints, enforce outbound network controls and restrict local exceptions to exact bases. Address checks alone cannot guarantee protection against DNS changes.

Exports contain sensitive text. Treat downloaded Markdown as untrusted content. Keep backups and exported files out of public directories.

## Reporting

Report issues privately through the repository's security advisory channel if enabled, or contact a maintainer privately. Include the affected version and a minimal reproduction using synthetic data. Omit real credentials, memories, personal information and raw deployment logs. Avoid public disclosure of unresolved issues.
