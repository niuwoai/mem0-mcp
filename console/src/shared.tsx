import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query'
import { Copy as CopyIcon, X } from 'lucide-react'
import { t, type Key } from './i18n'

export type Namespace = {
  id: string
  display_name: string
  note: string
  count: number | null
  archived: boolean
  tokens: string[]
  has_explicit_grant: boolean
  updated_at: number
  created_at: number
}
export const idPattern = /^[a-z0-9][a-z0-9._-]{0,63}$/
export const enc = encodeURIComponent
const providerErrors = [
  'blocked_base',
  'invalid_base',
  'embedding_locked',
  'missing_key',
  'unauthorized',
  'no_models',
]
export class Failure extends Error {
  constructor(public key: Key = 'failed') {
    super(key)
  }
}
export async function api<T = void>(
  path: string,
  data?: unknown,
  method = data === undefined ? 'GET' : 'POST',
  signal?: AbortSignal,
): Promise<T> {
  const res = await fetch('/api/' + path, {
    method,
    body: JSON.stringify(data),
    headers: { 'Content-Type': 'application/json' },
    cache: 'no-store',
    signal,
    redirect: 'error',
  })
  if (!res.ok) {
    const details = await res.json().catch(() => null)
    const reason = details?.error ?? details?.detail
    if (providerErrors.includes(reason)) throw new Failure(reason)
    throw new Failure(
      res.status === 401 || res.status === 403
        ? 'denied'
        : res.status === 413
          ? 'large'
          : res.status === 429
            ? 'limited'
            : 'failed',
    )
  }
  const text = await res.text()
  return text ? JSON.parse(text) : (undefined as T)
}
export function useGet<T>(path: string, interval?: number) {
  return useQuery({
    queryKey: [path],
    queryFn: ({ signal }) => api<T>(path, undefined, 'GET', signal),
    refetchInterval: interval,
  })
}
export const useSpaces = () => useGet<{ namespaces: Namespace[] }>('namespaces')
export function useAction() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (task: () => Promise<void>) => task(),
    gcTime: 0,
    onSuccess: () => {
      void client.invalidateQueries()
    },
  })
}
export function Feedback({
  result,
}: {
  result: { isPending: boolean; error: Error | null; isSuccess: boolean }
}) {
  return result.error ? (
    <p role="alert">{t(result.error instanceof Failure ? result.error.key : 'failed')}</p>
  ) : result.isPending || result.isSuccess ? (
    <p role="status">{t(result.isPending ? 'busy' : 'success')}</p>
  ) : null
}
export function Load<T>({ q, children }: { q: UseQueryResult<T>; children: (data: T) => ReactNode }) {
  if (q.isPending) return <p role="status">{t('loading')}</p>
  if (q.isError)
    return (
      <div className="row">
        <Feedback result={q} />
        <button onClick={() => void q.refetch()}>{t('retry')}</button>
      </div>
    )
  return children(q.data)
}
export function Modal({
  title,
  close,
  children,
  locked = false,
}: {
  title: string
  close: () => void
  children: ReactNode
  locked?: boolean
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const node = dialog.current!
    node.showModal()
    return () => node.close()
  }, [])
  return (
    <dialog
      aria-label={title}
      ref={dialog}
      onCancel={(e) => {
        e.preventDefault()
        if (!locked) close()
      }}
    >
      <header>
        <h2>{title}</h2>
        <button aria-label={t('close')} disabled={locked} onClick={close}>
          <X />
        </button>
      </header>
      {children}
    </dialog>
  )
}
export function Copy({ value, label }: { value: string; label?: string }) {
  const [state, set] = useState<Key>('copy')
  return (
    <button
      type="button"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(value)
          set('copied')
        } catch {
          set('manualCopy')
        }
        setTimeout(() => set('copy'), 2500)
      }}
    >
      <CopyIcon />
      {state === 'copy' && label ? label : t(state)}
    </button>
  )
}
export function Checks<T extends string>({
  items,
  values,
  set,
  label,
}: {
  items: T[]
  values: T[]
  set: (values: T[]) => void
  label: (v: T) => string
}) {
  return (
    <div className="row">
      {items.map((v) => (
        <label key={v}>
          <input
            type="checkbox"
            checked={values.includes(v)}
            onChange={(e) => set(e.target.checked ? [...values, v] : values.filter((x) => x !== v))}
          />
          {label(v)}
        </label>
      ))}
    </div>
  )
}
export function SpaceOptions({ spaces, value }: { spaces: Namespace[]; value: string }) {
  return (
    <>
      {!spaces.some((s) => s.id === value) && <option>{value}</option>}
      {spaces.map((s) => (
        <option key={s.id} value={s.id}>
          {s.display_name && s.display_name !== s.id ? `${s.display_name} (${s.id})` : s.id}
          {s.archived ? ` · ${t('archived')}` : ''}
        </option>
      ))}
    </>
  )
}
export function total(spaces: Namespace[]) {
  return spaces.some((s) => s.count == null) ? null : spaces.reduce((n, s) => n + (s.count ?? 0), 0)
}
