import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, Checks, enc, Failure, Feedback, Load, total, useAction, useGet, useSpaces } from './shared'
import { date, num, t } from './i18n'
import { parseRecords, sendBatches, type Entry, type Summary } from './importer'

type Field = 'id' | 'created_at' | 'updated_at' | 'metadata' | 'vector'
type Job = {
  id: string
  status: 'queued' | 'running' | 'done' | 'failed'
  format: string
  progress: number
  created_at: number
}
export function Exports({ id }: { id: string }) {
  const spaces = useSpaces(),
    action = useAction()
  const [all, every] = useState(!id),
    [selected, choose] = useState(id ? [id] : []),
    [fields, include] = useState<Field[]>(['id', 'created_at', 'updated_at']),
    [format, set] = useState('json')
  const jobs = useQuery({
    queryKey: ['exports'],
    queryFn: ({ signal }) => api<{ jobs: Job[] }>('exports', undefined, 'GET', signal),
    refetchInterval: (q) =>
      q.state.data?.jobs.some((j) => j.status === 'queued' || j.status === 'running') ? 2000 : false,
  })
  return (
    <>
      <Load q={spaces}>
        {({ namespaces }) => {
          const subset = namespaces.filter((n) => all || selected.includes(n.id))
          return (
            <section>
              <fieldset disabled={action.isPending}>
                <header>
                  <h2>{t('namespaces')}</h2>
                  <strong>
                    {t('estimate')} {num(total(subset))}
                  </strong>
                </header>
                <label>
                  <input type="checkbox" checked={all} onChange={(e) => every(e.target.checked)} />
                  {t('all')}
                </label>
                <fieldset disabled={all}>
                  <Checks
                    items={namespaces.map((n) => n.id)}
                    label={(key) => {
                      const n = namespaces.find((space) => space.id === key)!
                      return `${n.display_name || key} (${key} · ${num(n.count)})`
                    }}
                    values={all ? namespaces.map((n) => n.id) : selected}
                    set={choose}
                  />
                </fieldset>
                <h3>{t('fields')}</h3>
                <Checks<Field>
                  items={['id', 'created_at', 'updated_at', 'metadata', 'vector']}
                  values={fields}
                  set={include}
                  label={t}
                />
                <div className="row">
                  <select aria-label={t('format')} value={format} onChange={(e) => set(e.target.value)}>
                    {['json', 'jsonl', 'md', 'csv', 'zip'].map((f) => (
                      <option value={f} key={f}>
                        {f === 'md' ? 'Markdown' : f.toUpperCase()}
                      </option>
                    ))}
                  </select>
                  <button
                    disabled={!all && (!selected.length || subset.length !== selected.length)}
                    className="primary"
                    onClick={() =>
                      action.mutate(() =>
                        api('exports', { namespaces: all ? [] : selected, format, fields }),
                      )
                    }
                  >
                    {t('start')}
                  </button>
                </div>
              </fieldset>
            </section>
          )
        }}
      </Load>
      <Feedback result={action} />
      <section>
        <h2>{t('jobs')}</h2>
        <Load q={jobs}>
          {({ jobs }) =>
            jobs.length
              ? jobs.map((job) => (
                  <article key={job.id} className="row">
                    <strong>{job.format.toUpperCase()}</strong>
                    <small className="grow">
                      {date(job.created_at)} · {job.id}
                    </small>
                    <span>
                      {t(job.status)} {num(job.progress)}%
                    </span>
                    {job.status === 'done' && (
                      <a download href={`/api/exports/${enc(job.id)}/download`}>
                        {t('download')}
                      </a>
                    )}
                    {job.status === 'failed' && (
                      <button
                        disabled={action.isPending}
                        onClick={() => action.mutate(() => api(`exports/${enc(job.id)}/retry`, {}))}
                      >
                        {t('retry')}
                      </button>
                    )}
                  </article>
                ))
              : t('empty')
          }
        </Load>
      </section>
    </>
  )
}
export function Imports() {
  const [records, set] = useState<Entry[]>([]),
    [result, show] = useState<Summary>(),
    [applied, done] = useState(false),
    [progress, report] = useState(0),
    [cancelled, setCancelled] = useState<'previewCancelled' | 'importCancelled'>()
  const operation = useAction(),
    request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])
  function run(preview: boolean, file?: File) {
    const controller = new AbortController()
    request.current = controller
    setCancelled(undefined)
    controller.signal.addEventListener('abort', () => {
      setCancelled(preview ? 'previewCancelled' : 'importCancelled')
    }, { once: true })
    show(undefined)
    report(0)
    done(false)
    operation.mutate(async () => {
      const data = file ? parseRecords(await file.text()) : records
      if (controller.signal.aborted) throw new Failure()
      set(data)
      const response = await sendBatches(data, preview, report, controller.signal)
      show(response)
      done(!preview)
    })
  }
  return (
    <section>
      <p>{t('importHelp')}</p>
      <fieldset disabled={operation.isPending}>
        <label>
          {t('file')}
          <input
            type="file"
            accept=".json,.jsonl,.ndjson"
            onChange={(e) => {
              const file = e.target.files?.[0]
              e.target.value = ''
              if (file) {
                set([])
                run(true, file)
              }
            }}
          />
        </label>
        {records.length > 0 && (
          <>
            <p>
              {num(progress)} / {num(records.length)}
            </p>
            {result && (
              <p>
                {t(applied ? 'imported' : 'accepted')} {num(result.accepted)}　{t('skipped')}{' '}
                {num(result.skipped)}
              </p>
            )}
            {!applied && (
              <>
                <button onClick={() => run(true)}>{t('preview')}</button>{' '}
                <button
                  className="primary"
                  disabled={!result?.accepted}
                  onClick={() => {
                    if (confirm(t('confirm'))) run(false)
                  }}
                >
                  {t('apply')}
                </button>
              </>
            )}
          </>
        )}
      </fieldset>
      {cancelled ? <p role="status">{t(cancelled)}</p> : <Feedback result={operation} />}
      {operation.isPending && <button onClick={() => request.current?.abort()}>{t('cancel')}</button>}
    </section>
  )
}
export function Backup() {
  return (
    <section>
      {(['snapshot', 'recover', 'migrate'] as const).map((k, i) => (
        <article key={k}>
          <h2>{t(k)}</h2>
          {!i && <p>{t('step1')}</p>}
          <p>{t((['step2', 'step3', 'step4'] as const)[i])}</p>
        </article>
      ))}
    </section>
  )
}
type Event = {
  id: number
  action: string
  namespace: string | null
  token_id: string | null
  status: number
  created_at: number
}
export function Audit() {
  const [filter, set] = useState(''),
    [stack, page] = useState<number[]>([])
  const params = new URLSearchParams()
  if (filter) params.set('action', filter)
  if (stack.length) params.set('before', String(stack.at(-1)))
  const q = useGet<{ events: Event[]; next: number | null }>('audit?' + params)
  return (
    <>
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault()
          set(String(new FormData(e.currentTarget).get('action')).trim())
          page([])
        }}
      >
        <input type="search" name="action" placeholder={t('filter')} aria-label={t('action')} />
        <button>{t('search')}</button>
      </form>
      <Load q={q}>
        {({ events, next }) => (
          <section>
            <div className="scroll">
              {events.length ? (
                <table>
                  <thead>
                    <tr>
                      {(['time', 'action', 'ns', 'token', 'state'] as const).map((k) => (
                        <th key={k}>{t(k)}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {events.map((event) => (
                      <tr key={event.id}>
                        <td>{date(event.created_at)}</td>
                        <td>{event.action}</td>
                        <td>{event.namespace || '—'}</td>
                        <td>{event.token_id || '—'}</td>
                        <td>{event.status}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                t('empty')
              )}
            </div>
            <div className="row">
              <button disabled={!stack.length} onClick={() => page(stack.slice(0, -1))}>
                {t('prev')}
              </button>
              <button
                disabled={next == null}
                onClick={() => {
                  if (next != null) page([...stack, next])
                }}
              >
                {t('next')}
              </button>
            </div>
          </section>
        )}
      </Load>
    </>
  )
}
