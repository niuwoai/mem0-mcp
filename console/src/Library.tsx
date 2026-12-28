import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { FolderPlus, Plus, Search } from 'lucide-react'
import {
  api,
  Copy,
  enc,
  Failure,
  Feedback,
  idPattern,
  Load,
  Modal,
  SpaceOptions,
  useAction,
  useSpaces,
  type Namespace,
} from './shared'
import { Markdown } from './Markdown'
import { date, locale, num, t } from './i18n'

const fresh = { id: '', display_name: '', note: '', archived: false }
export function Namespaces() {
  const spaces = useSpaces(),
    action = useAction()
  const [editing, set] = useState<typeof fresh | null>(null)
  const [creating, create] = useState(false)
  const open = (space?: Namespace) => {
    action.reset()
    create(!space)
    set(
      space
        ? { id: space.id, display_name: space.display_name, note: space.note, archived: space.archived }
        : fresh,
    )
  }
  return (
    <Load q={spaces}>
      {({ namespaces }) => (
        <>
          <button className="primary" onClick={() => open()}>
            <FolderPlus />
            {t('newNs')}
          </button>
          {!editing && <Feedback result={action} />}
          <section>
            {!namespaces.length && t('empty')}
            {namespaces.map((s) => (
              <article key={s.id}>
                <header>
                  <h2>
                    {s.display_name || s.id} <small>{s.id}</small>
                  </h2>
                  <b>{s.archived ? t('archived') : t('active')}</b>
                </header>
                {s.note && <p>{s.note}</p>}
                <div className="row">
                  <strong>
                    {t('count')} {num(s.count)}
                  </strong>
                  <small>
                    {t('associated')} {s.tokens.join(', ') || '—'}
                  </small>
                </div>
                <p>
                  <small>
                    {t('created_at')} {date(s.created_at)}　{t('updated_at')} {date(s.updated_at)}
                  </small>
                </p>
                <fieldset className="row" disabled={action.isPending}>
                  <a href={`#memories/${s.id}`}>{t('view')}</a>
                  <button onClick={() => open(s)}>{t('edit')}</button>
                  <a href={`#exports/${s.id}`}>{t('export')}</a>
                  <button
                    onClick={() => {
                      if (confirm(t(s.archived ? 'restoreWarn' : 'archiveWarn')))
                        action.mutate(() =>
                          api('namespaces', {
                            id: s.id,
                            note: s.note,
                            display_name: s.display_name,
                            archived: !s.archived,
                          }),
                        )
                    }}
                  >
                    {t(s.archived ? 'restore' : 'archive')}
                  </button>
                  <button
                    className="danger"
                    title={t('removeHint')}
                    disabled={!s.archived || s.count !== 0 || s.has_explicit_grant}
                    onClick={() => {
                      if (prompt(`${t('typeId')} · ${s.id}`) === s.id && confirm(t('confirm')))
                        action.mutate(() => api(`namespaces/${s.id}/remove`, { confirmation: s.id }))
                    }}
                  >
                    {t('remove')}
                  </button>
                </fieldset>
              </article>
            ))}
          </section>
          <small>{t('removeHint')}</small>
          {editing && (
            <Modal
              title={t(creating ? 'newNs' : 'edit')}
              locked={action.isPending}
              close={() => {
                action.reset()
                set(null)
              }}
            >
              <form
                onSubmit={(e) => {
                  e.preventDefault()
                  action.mutate(async () => {
                    if (
                      !idPattern.test(editing.id) ||
                      (creating && namespaces.some((x) => x.id === editing.id))
                    )
                      throw new Failure('invalidNs')
                    await api('namespaces', {
                      ...editing,
                      display_name: editing.display_name.trim() || editing.id,
                    })
                    set(null)
                  })
                }}
              >
                <fieldset disabled={action.isPending}>
                  {(['id', 'display_name', 'note'] as const).map((k) => (
                    <label key={k}>
                      {t(k === 'display_name' ? 'name' : k)}
                      <input
                        required={k === 'id'}
                        disabled={k === 'id' && !creating}
                        value={editing[k]}
                        onChange={(e) => set({ ...editing, [k]: e.target.value })}
                      />
                    </label>
                  ))}
                  <button className="primary">{t('save')}</button>
                </fieldset>
                <Feedback result={action} />
              </form>
            </Modal>
          )}
        </>
      )}
    </Load>
  )
}

type Memory = { id: string; memory: string; created_at?: number; updated_at?: number; score?: number }
const blank = { id: '', memory: '' }
export function Memories({ namespace }: { namespace: string }) {
  const spaces = useSpaces(),
    action = useAction()
  const [query, search] = useState(''),
    [draft, type] = useState(''),
    [item, set] = useState<Memory | null>(null),
    [infer, extract] = useState(true),
    [unchanged, mark] = useState(false)
  const q = useQuery({
    queryKey: ['memories', namespace, query],
    queryFn: ({ signal }) =>
      api<{ results: Memory[] }>(
        query ? 'search' : `memories?namespace=${enc(namespace)}&limit=100`,
        query ? { namespace, query, limit: 100 } : undefined,
        undefined,
        signal,
      ),
  })
  const open = (m: Memory) => {
    action.reset()
    extract(true)
    mark(false)
    set(m)
  }
  return (
    <>
      <div className="row">
        <select
          aria-label={t('ns')}
          value={namespace}
          onChange={(e) => (location.hash = 'memories/' + e.target.value)}
        >
          <SpaceOptions spaces={spaces.data?.namespaces ?? []} value={namespace} />
        </select>
        <Load q={spaces}>{() => null}</Load>
        <form
          className="row grow"
          onSubmit={(e) => {
            e.preventDefault()
            search(draft.trim())
          }}
        >
          <input
            className="grow"
            type="search"
            aria-label={t('search')}
            placeholder={t('query')}
            value={draft}
            onChange={(e) => type(e.target.value)}
          />
          <button>
            <Search />
            {t('search')}
          </button>
          {query && (
            <button
              type="button"
              onClick={() => {
                search('')
                type('')
              }}
            >
              {t('clear')}
            </button>
          )}
        </form>
        <button className="primary" onClick={() => open(blank)}>
          <Plus />
          {t('newMemory')}
        </button>
      </div>
      {!item &&
        (unchanged && action.isSuccess ? (
          <p role="status">{t('noChanges')}</p>
        ) : (
          <Feedback result={action} />
        ))}
      <Load q={q}>
        {({ results }) => (
          <section>
            {results.length === 0 && t(query ? 'noResults' : 'empty')}
            {results.map((m) => (
              <article key={m.id}>
                <Markdown text={m.memory} />
                <footer className="row">
                  <Copy value={m.id} label={m.id.slice(0, 8)} />
                  <small className="grow">{date(m.updated_at ?? m.created_at)}</small>
                  {typeof m.score === 'number' && (
                    <b>
                      {t('score')} {m.score.toLocaleString(locale, { maximumFractionDigits: 3 })}
                    </b>
                  )}
                  <button onClick={() => open(m)} disabled={action.isPending}>
                    {t('edit')}
                  </button>
                  <button
                    className="danger"
                    disabled={action.isPending}
                    onClick={() => {
                      if (confirm(t('confirm'))) {
                        mark(false)
                        action.mutate(() =>
                          api(`memories/${enc(m.id)}?namespace=${enc(namespace)}`, undefined, 'DELETE'),
                        )
                      }
                    }}
                  >
                    {t('remove')}
                  </button>
                </footer>
              </article>
            ))}
            {results.length === 100 && <small>{t('limit')}</small>}
          </section>
        )}
      </Load>
      {item && (
        <Modal
          title={`${t(item.id ? 'edit' : 'newMemory')} · ${namespace}`}
          close={() => {
            action.reset()
            set(null)
          }}
          locked={action.isPending}
        >
          <form
            onSubmit={(e) => {
              e.preventDefault()
              action.mutate(async () => {
                const text = item.memory
                if (item.id) await api(`memories/${enc(item.id)}`, { namespace, text }, 'PUT')
                else {
                  const data = await api<{ results?: unknown[] }>('memories', { namespace, text, infer })
                  mark(data?.results?.length === 0)
                  search('')
                  type('')
                }
                set(null)
              })
            }}
          >
            <fieldset disabled={action.isPending}>
              <label>
                {t('content')}
                <textarea
                  required
                  rows={9}
                  value={item.memory}
                  onChange={(e) => set({ ...item, memory: e.target.value })}
                />
              </label>
              {!item.id && (
                <label>
                  <input type="checkbox" checked={infer} onChange={(e) => extract(e.target.checked)} />
                  {t('infer')}
                </label>
              )}
              <details>
                <summary>{t('preview')}</summary>
                <Markdown text={item.memory} />
              </details>
              <button disabled={!item.memory.trim()} className="primary">
                {t('save')}
              </button>
            </fieldset>
            <Feedback result={action} />
          </form>
        </Modal>
      )}
    </>
  )
}
