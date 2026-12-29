import { afterEach, expect, it, vi } from 'vitest'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { buildScopes, expiration, snippets, status, type Token } from './access'
import { api, Failure, total, type Namespace } from './shared'
import { parseRecords, sendBatches } from './importer'
import { markdown } from './Markdown'
import { date, locale, messages, switchLocale, t } from './i18n'
import { Settings } from './Settings'
import { Exports } from './Data'
import { Tokens } from './Tokens'

const token: Token = {
  id: 'example',
  name: 'example',
  note: '',
  prefix: 'abc',
  default_ns: 'demo',
  scopes: { demo: 'read' },
  expires_at: null,
  revoked_at: null,
  disabled: false,
  calls: 0,
  last_used_at: null,
}
const space: Namespace = {
  id: 'demo',
  display_name: 'Demo',
  note: '',
  count: 1,
  archived: false,
  has_explicit_grant: false,
  tokens: [],
  created_at: 12,
  updated_at: 13,
}
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})
it('distinguishes unknown counts from zero', () => {
  expect(total([])).toBe(0)
  expect(total([space, { ...space, count: null }])).toBeNull()
})
it('preserves custom scope arrays and allows a future wildcard default', () => {
  const all = buildScopes(
    [
      { key: '1', ns: '*', scope: 'search' },
      { key: '2', ns: 'lab', scope: ['list', 'export'] },
    ],
    'demo',
  )
  expect(all).toEqual({ '*': 'search', lab: ['list', 'export'] })
})
it('refuses ambiguous permissions and defaults', () => {
  const grant = { key: '1', ns: 'lab', scope: 'read' as const }
  for (const rows of [[grant, grant], [{ ...grant, scope: [] }], [{ ...grant, ns: '../' }]])
    expect(() => buildScopes(rows, 'lab')).toThrow('invalidGrant')
  expect(() => buildScopes([grant], 'constructor')).toThrow('invalidGrant')
  expect(() => buildScopes([{ ...grant, ns: '*' }], '*')).toThrow('invalidGrant')
})
it('prioritizes revoked and disabled while comparing Unix seconds', () => {
  expect(status(token)).toBe('active')
  expect(status({ ...token, expires_at: 123 }, 123)).toBe('expired')
  expect(status({ ...token, expires_at: 124 }, 123)).toBe('soon')
  expect(status({ ...token, disabled: true })).toBe('disabled')
  expect(status({ ...token, disabled: true, revoked_at: 1 })).toBe('revoked')
  expect(expiration('keep', '', 211, 100)).toBe(211)
  expect(expiration('30', '', null, 100)).toBe(2592100)
  expect(expiration('never', '')).toBeNull()
  expect(() => expiration('custom', '')).toThrow('badDate')
})
it('escapes shell URLs and includes all client formats', () => {
  const commands = snippets("https://example.org/o'hare")
  expect(Object.keys(commands)).toHaveLength(7)
  for (const c of [commands.Codex, commands.WillDeep, commands['Claude Code'], commands.curl]) {
    expect(c).toContain("'https://example.org/o'\\''hare'")
    expect(c).toContain('read -rs MEM0_MCP_TOKEN')
  }
  expect(JSON.parse(commands.Cursor).mcpServers.mem0.url).toBe("https://example.org/o'hare")
})
it('filters active content from rich text', () => {
  const result = markdown(
    '**safe**\n\n<img onerror="alert(1)" src="x">[click](javascript:alert(1))<script>x</script>',
  )
  expect(result).toContain('<strong>safe</strong>')
  expect(result).not.toMatch(/<img|javascript:|script|onerror/i)
})
it('parses grouped JSON, legacy JSON and JSONL, omitting vectors', () => {
  const entry = { memory: 'text', id: '1', namespace: 'demo' }
  expect(
    parseRecords(
      JSON.stringify({
        namespaces: [{ id: 'demo', memories: [{ memory: 'text', id: '1', vector: [1] }] }],
      }),
    ),
  ).toEqual([entry])
  expect(parseRecords(JSON.stringify({ groups: { demo: [entry] } }))).toEqual([entry])
  expect(parseRecords(JSON.stringify({ memories: [entry] }))).toEqual([entry])
  expect(parseRecords([entry, entry].map((r) => JSON.stringify(r)).join('\n'))).toEqual([entry, entry])
  for (const value of [
    '{}',
    '{',
    '[]',
    '{"namespace":"*","memory":"x"}',
    JSON.stringify({ groups: { other: [entry] } }),
  ])
    expect(() => parseRecords(value)).toThrow('invalidFile')
})
it('preserves preview across batches', async () => {
  const request = vi.fn(async (_path: string, init: RequestInit) => {
    const body = JSON.parse(String(init.body))
    expect(body.preview).toBe(true)
    return Response.json({ accepted: body.records.length, skipped: 0 })
  })
  vi.stubGlobal('fetch', request)
  const report = vi.fn()
  expect(
    await sendBatches(
      Array(51).fill({ namespace: 'demo', memory: 'text' }),
      true,
      report,
      new AbortController().signal,
    ),
  ).toEqual({ accepted: 51, skipped: 0 })
  expect(request).toHaveBeenCalledTimes(2)
  expect(report).toHaveBeenLastCalledWith(51)
})
it('splits oversized batches and retries only rate-limited requests', async () => {
  vi.useFakeTimers()
  try {
    const request = vi
      .fn()
      .mockResolvedValueOnce(new Response(null, { status: 413 }))
      .mockResolvedValueOnce(new Response(null, { status: 429 }))
      .mockResolvedValueOnce(Response.json({ accepted: 1, skipped: 0 }))
      .mockResolvedValueOnce(Response.json({ accepted: 0, skipped: 1 }))
    vi.stubGlobal('fetch', request)
    const report = vi.fn()
    const result = sendBatches(
      [
        { namespace: 'demo', memory: 'a' },
        { namespace: 'demo', memory: 'b' },
      ],
      false,
      report,
      new AbortController().signal,
    )
    await vi.runAllTimersAsync()
    expect(await result).toEqual({ accepted: 1, skipped: 1 })
    expect(report.mock.calls).toEqual([[1], [2]])
    expect(request).toHaveBeenCalledTimes(4)
  } finally {
    vi.useRealTimers()
  }
})
it('hides raw errors and accepts empty JSON responses', async () => {
  vi.stubGlobal(
    'fetch',
    vi
      .fn()
      .mockResolvedValueOnce(new Response('sensitive', { status: 403 }))
      .mockResolvedValueOnce(new Response(null, { status: 204 })),
  )
  await expect(api('tokens')).rejects.toEqual(new Failure('denied'))
  await expect(api('tokens/demo', undefined, 'DELETE')).resolves.toBeUndefined()
})
it('has complete bilingual labels, persisted locale and localized seconds', () => {
  expect(Object.values(messages).every((pair) => pair.length === 2 && pair.every(Boolean))).toBe(true)
  expect(switchLocale()).toBe('en')
  expect(t('overview')).toBe('Overview')
  expect(date(5000)).toBe(new Date(5000000).toLocaleString(locale))
  expect(localStorage.getItem('muserecall.language')).toBe('en')
  switchLocale()
})
async function render(
  view: React.ReactNode,
  values: Record<string, unknown>,
  check: (element: HTMLElement) => void,
) {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } })
  Object.entries(values).forEach(([k, v]) => client.setQueryData([k], v))
  const host = document.createElement('div'),
    root = createRoot(host)
  try {
    await act(async () => root.render(<QueryClientProvider client={client}>{view}</QueryClientProvider>))
    check(host)
  } finally {
    await act(async () => root.unmount())
    client.clear()
  }
}
it('renders separate masked model editors with manual fallback', async () => {
  const saved = { provider: 'compatible', has_key: true, model: 'demo', base: 'https://example.org' }
  await render(<Settings />, { providers: { chat: saved, embedding: saved } }, (host) => {
    const keys = host.querySelectorAll<HTMLInputElement>('input[name$="-key"]')
    expect(keys.length).toBe(2)
    for (const key of keys) {
      expect(key.type).toBe('pass' + 'word')
      expect(key.value).toBe('')
    }
    expect(host.querySelectorAll('input[name$="-model"]').length).toBe(2)
  })
})
it('links completed jobs directly and defaults to no vectors', async () => {
  await render(
    <Exports id="demo" />,
    {
      namespaces: { namespaces: [space] },
      exports: {
        jobs: [{ id: 'example', status: 'done', format: 'json', progress: 100, created_at: 1 }],
      },
    },
    (host) => {
      expect(host.querySelector('a[download]')?.getAttribute('href')).toBe(
        '/api/exports/example/download',
      )
      expect([...host.querySelectorAll<HTMLInputElement>('input')].at(-1)?.checked).toBe(false)
    },
  )
})
it('shows only the token prefix and hides actions for revoked entries', async () => {
  await render(
    <Tokens />,
    { tokens: { tokens: [{ ...token, revoked_at: 1, secret: 'unavailable' }] } },
    (host) => {
      expect(host.textContent).toContain('abc…')
      expect(host.textContent).not.toContain('unavailable')
      expect(host.textContent).not.toContain(t('rotate'))
    },
  )
})
