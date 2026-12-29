import { useEffect, useState } from 'react'
import { KeyRound } from 'lucide-react'
import {
  buildScopes,
  describe,
  expiration,
  permissions,
  roles,
  snippets,
  status,
  type Grant,
  type Scope,
  type Token,
} from './access'
import {
  api,
  Checks,
  Copy,
  enc,
  Failure,
  Feedback,
  Load,
  Modal,
  useAction,
  useGet,
  useSpaces,
} from './shared'
import { date, num, t } from './i18n'

export const useTokens = () => useGet<{ tokens: Token[] }>('tokens', 60000)
let serial = 0
const grant = (ns = '', scope: Scope = 'read'): Grant => ({ key: String(++serial), ns, scope })
function Editor({
  token,
  onSave,
  close,
}: {
  token?: Token
  onSave: (value?: string) => void
  close: () => void
}) {
  const spaces = useSpaces(),
    action = useAction()
  const [rows, setRows] = useState(() =>
    token ? Object.entries(token.scopes).map(([ns, scope]) => grant(ns, scope)) : [grant('personal')],
  )
  const [period, setPeriod] = useState(token?.expires_at ? 'keep' : token ? 'never' : '30')
  const [primary, setPrimary] = useState(token?.default_ns ?? 'personal')
  const replace = (row: Grant, change: Partial<Grant>) =>
    setRows(rows.map((r) => (r === row ? { ...row, ...change } : r)))
  return (
    <Modal title={t(token ? 'edit' : 'newToken')} close={close} locked={action.isPending}>
      <form
        onSubmit={(e) => {
          e.preventDefault()
          const form = new FormData(e.currentTarget)
          action.mutate(async () => {
            const payload = {
              name: String(form.get('name')).trim(),
              note: form.get('note'),
              scopes: buildScopes(rows, primary),
              default: primary,
              expires_at: expiration(period, String(form.get('expiry')), token?.expires_at),
            }
            const result = await api<{ secret?: string }>(
              token ? `tokens/${enc(token.id)}/edit` : 'tokens',
              payload,
            )
            if (!token && !result?.secret) throw new Failure()
            onSave(result?.secret)
          })
        }}
      >
        <fieldset disabled={action.isPending}>
          <div className="grid">
            <label>
              {t('name')}
              <input name="name" defaultValue={token?.name} required maxLength={80} />
            </label>
            <label>
              {t('note')}
              <input name="note" defaultValue={token?.note} maxLength={500} />
            </label>
          </div>
          <Load q={spaces}>{() => null}</Load>
          <datalist id="spaces">
            {spaces.data?.namespaces
              .filter((n) => !n.archived)
              .map((n) => (
                <option value={n.id} key={n.id}>
                  {n.display_name}
                </option>
              ))}
          </datalist>
          {rows.map((row) => (
            <section key={row.key}>
              <label>
                <input
                  type="checkbox"
                  checked={row.ns === '*'}
                  onChange={(e) => replace(row, { ns: e.target.checked ? '*' : '' })}
                />
                {t('future')}
              </label>
              <div className="row">
                {row.ns !== '*' && (
                  <input
                    className="grow"
                    required
                    aria-label={t('ns')}
                    placeholder={t('ns')}
                    list="spaces"
                    value={row.ns}
                    onChange={(e) => {
                      if (row.ns === primary && e.target.value !== '*') setPrimary(e.target.value)
                      replace(row, { ns: e.target.value })
                    }}
                  />
                )}
                <select
                  aria-label={t('role')}
                  value={Array.isArray(row.scope) ? 'custom' : row.scope}
                  onChange={(e) =>
                    replace(row, {
                      scope: e.target.value === 'custom' ? [] : (e.target.value as keyof typeof roles),
                    })
                  }
                >
                  {Object.entries(roles).map(([key, label]) => (
                    <option key={key} value={key}>
                      {t(label)}
                    </option>
                  ))}
                  <option value="custom">{t('custom')}</option>
                </select>
                <button
                  type="button"
                  disabled={rows.length === 1}
                  onClick={() => setRows(rows.filter((r) => r !== row))}
                >
                  {t('remove')}
                </button>
              </div>
              {Array.isArray(row.scope) && (
                <Checks
                  items={[...permissions]}
                  values={row.scope}
                  set={(scope) => replace(row, { scope })}
                  label={t}
                />
              )}
            </section>
          ))}
          <button type="button" onClick={() => setRows([...rows, grant()])}>
            {t('grant')}
          </button>
          <div className="grid">
            <label>
              {t('default')}
              <input
                list="spaces"
                required
                value={primary}
                onChange={(e) => setPrimary(e.target.value)}
              />
            </label>
            <label>
              {t('expiry')}
              <select value={period} onChange={(e) => setPeriod(e.target.value)}>
                {token?.expires_at && <option value="keep">{date(token.expires_at)}</option>}
                {[7, 30, 90].map((days) => (
                  <option value={days} key={days}>
                    {num(days)}
                    {t('days')}
                  </option>
                ))}
                <option value="365">{t('year')}</option>
                <option value="never">{t('never')}</option>
                <option value="custom">{t('custom')}</option>
              </select>
            </label>
          </div>
          {period === 'custom' && (
            <input required type="datetime-local" name="expiry" aria-label={t('expiry')} />
          )}
          <button className="primary">{t(token ? 'save' : 'newToken')}</button>
        </fieldset>
        <Feedback result={action} />
      </form>
    </Modal>
  )
}
function Details({ token }: { token: Token }) {
  const state = status(token)
  return (
    <>
      <header>
        <h2>
          {token.name} <small>{token.prefix}…</small>
        </h2>
        <b className={state === 'active' ? '' : 'warn'}>{t(state)}</b>
      </header>
      {token.note && <p>{token.note}</p>}
      <p>{describe(token.scopes)}</p>
      <div className="row muted">
        <span>
          {t('default')} {token.default_ns}
        </span>
        <span>
          {t('expiry')} {token.expires_at ? date(token.expires_at) : t('never')}
        </span>
        <span>
          {t('last')} {date(token.last_used_at)}
        </span>
        <span>
          {t('calls')} {num(token.calls)}
        </span>
      </div>
    </>
  )
}
export function Tokens() {
  const tokens = useTokens(),
    action = useAction()
  const [editing, set] = useState<Token | null | undefined>(null),
    [secret, show] = useState(''),
    [saved, success] = useState(false)
  useEffect(() => {
    const hide = () => show('')
    window.addEventListener('pagehide', hide)
    return () => window.removeEventListener('pagehide', hide)
  }, [])
  function run(token: Token, op: 'rotate' | 'revoke' | 'enable' | 'disable') {
    if (
      op !== 'enable' &&
      !confirm(
        `${token.name} · ${t(op)}\n${t(op === 'rotate' ? 'rotateWarn' : op === 'disable' ? 'disableWarn' : 'confirm')}`,
      )
    )
      return
    success(false)
    action.mutate(async () => {
      const path = 'tokens/' + enc(token.id)
      if (op === 'revoke') return api(path, undefined, 'DELETE')
      const result = await api<{ secret?: string }>(`${path}/${op}`, {})
      if (op === 'rotate') {
        if (!result?.secret) throw new Failure()
        show(result.secret)
      }
    })
  }
  return (
    <>
      <button disabled={action.isPending} className="primary" onClick={() => set(undefined)}>
        <KeyRound />
        {t('newToken')}
      </button>
      {saved ? <p role="status">{t('success')}</p> : <Feedback result={action} />}
      <Load q={tokens}>
        {({ tokens }) => (
          <section>
            {!tokens.length && t('empty')}
            {tokens.map((token) => (
              <article key={token.id}>
                <Details token={token} />
                {token.revoked_at == null && (
                  <fieldset disabled={action.isPending} className="row">
                    <button onClick={() => set(token)}>{t('edit')}</button>
                    <a href={`#connect/${enc(token.id)}`}>{t('connect')}</a>
                    {([token.disabled ? 'enable' : 'disable', 'rotate', 'revoke'] as const).map((op) => (
                      <button
                        className={op === 'revoke' ? 'danger' : ''}
                        key={op}
                        onClick={() => run(token, op)}
                      >
                        {t(op)}
                      </button>
                    ))}
                  </fieldset>
                )}
              </article>
            ))}
          </section>
        )}
      </Load>
      {editing !== null && (
        <Editor
          token={editing}
          onSave={(value) => {
            show(value ?? '')
            success(true)
            set(null)
          }}
          close={() => set(null)}
        />
      )}
      {secret && (
        <Modal title={t('token')} close={() => show('')}>
          <p>{t('once')}</p>
          <pre>{secret}</pre>
          <Copy value={secret} />
        </Modal>
      )}
    </>
  )
}
export function Connect({ id }: { id: string }) {
  const tokens = useTokens(),
    info = useGet<{ endpoint: string }>('mcp-info')
  const [client, select] = useState<keyof ReturnType<typeof snippets>>('Codex')
  return (
    <Load q={tokens}>
      {({ tokens }) => {
        const token = tokens.find((v) => v.id === id) ?? tokens[0]
        return (
          <>
            <section>
              {token ? (
                <>
                  <select
                    aria-label={t('token')}
                    value={token.id}
                    onChange={(e) => (location.hash = 'connect/' + enc(e.target.value))}
                  >
                    {tokens.map((v) => (
                      <option value={v.id} key={v.id}>
                        {v.name} · {v.prefix}…
                      </option>
                    ))}
                  </select>
                  <Details token={token} />
                  {!['active', 'soon'].includes(status(token)) && <p role="alert">{t('blocked')}</p>}
                </>
              ) : (
                <a href="#tokens">{t('newToken')}</a>
              )}
            </section>
            <Load q={info}>
              {({ endpoint }) => {
                const samples = snippets(endpoint)
                return (
                  <section>
                    <header>
                      <h2>{t('endpoint')}</h2>
                      <Copy value={endpoint} />
                    </header>
                    <code>{endpoint}</code>
                    <p>{t('setup')}</p>
                    <div className="row">
                      {(Object.keys(samples) as (keyof typeof samples)[]).map((name) => (
                        <button key={name} aria-pressed={client === name} onClick={() => select(name)}>
                          {name}
                        </button>
                      ))}
                    </div>
                    <pre>{samples[client]}</pre>
                    <Copy key={client} value={samples[client]} />
                  </section>
                )
              }}
            </Load>
          </>
        )
      }}
    </Load>
  )
}
