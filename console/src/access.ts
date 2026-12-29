import { Failure, idPattern } from './shared'
import { t } from './i18n'
export const roles = {
  search: 'onlySearch',
  read: 'onlyRead',
  append: 'append',
  write: 'write',
  full: 'full',
} as const
export const permissions = ['read', 'list', 'search', 'add', 'update', 'delete', 'export'] as const
export type Scope = keyof typeof roles | (typeof permissions)[number][]
export type Token = {
  id: string
  name: string
  note: string
  prefix: string
  default_ns: string
  scopes: Record<string, Scope>
  expires_at: number | null
  revoked_at: number | null
  disabled: boolean
  calls: number
  last_used_at: number | null
}
export type Grant = { key: string; ns: string; scope: Scope }
const day = 86400
export const now = () => Math.floor(Date.now() / 1000)
export function status(token: Token, time = now()) {
  if (token.revoked_at != null) return 'revoked'
  if (token.disabled) return 'disabled'
  if (token.expires_at == null) return 'active'
  if (token.expires_at <= time) return 'expired'
  return token.expires_at <= time + 7 * day ? 'soon' : 'active'
}
export function expiration(period: string, date: string, original?: number | null, time = now()) {
  if (period === 'never') return null
  const end =
    period === 'keep'
      ? original
      : period === 'custom'
        ? Math.floor(Date.parse(date) / 1000)
        : time + Number(period) * day
  if (!end || !Number.isSafeInteger(end) || end <= time) throw new Failure('badDate')
  return end
}
export function buildScopes(grants: Grant[], primary: string) {
  const scopes: Record<string, Scope> = Object.create(null)
  for (const { ns, scope } of grants) {
    if ((ns !== '*' && !idPattern.test(ns)) || Object.hasOwn(scopes, ns) || !scope.length)
      throw new Failure('invalidGrant')
    scopes[ns] = scope
  }
  if (!idPattern.test(primary) || !(scopes[primary] || scopes['*'])) throw new Failure('invalidGrant')
  return scopes
}
export function describe(scopes: Token['scopes']) {
  return Object.entries(scopes)
    .map(
      ([ns, scope]) =>
        `${ns === '*' ? t('future') : ns} · ${Array.isArray(scope) ? scope.map(t).join(', ') : t(roles[scope])}`,
    )
    .join(' / ')
}
export function snippets(endpoint: string) {
  const url = "'" + endpoint.replaceAll("'", "'\\''") + "'"
  const prefix =
    '{ [ -n "$MEM0_MCP_TOKEN" ] || { printf "API Key: " && read -rs MEM0_MCP_TOKEN && printf "\\n"; }; } && [ -n "$MEM0_MCP_TOKEN" ] && export MEM0_MCP_TOKEN && '
  const header = '--header "Authorization: Bearer $MEM0_MCP_TOKEN"'
  const config = JSON.stringify(
    { mcpServers: { mem0: { url: endpoint, headers: { Authorization: 'Bearer <MEM0_MCP_TOKEN>' } } } },
    null,
    2,
  )
  return {
    Codex: prefix + `codex mcp add mem0 --url ${url} --bearer-token-env-var MEM0_MCP_TOKEN`,
    'Claude Code': prefix + `claude mcp add --transport http --scope user mem0 ${url} ${header}`,
    WillDeep: prefix + `willdeep mcp add --transport http --bearer-env MEM0_MCP_TOKEN mem0 ${url}`,
    Cursor: config,
    JSON: config,
    TOML: `[mcp_servers.mem0]\nurl = ${JSON.stringify(endpoint)}\nbearer_token_env_var = "MEM0_MCP_TOKEN"`,
    curl:
      prefix +
      `curl ${url} ${header} -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"test","version":"1"}}}'`,
  }
}
