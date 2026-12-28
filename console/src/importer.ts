import { api, Failure, idPattern } from './shared'
export type Entry = { namespace: string; memory: string; id?: string }
export type Summary = { accepted: number; skipped: number }
function object(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v)
}
function invalid(): never {
  throw new Failure('invalidFile')
}
export function parseRecords(source: string): Entry[] {
  const text = source.replace(/^\uFEFF/, '').trim()
  let raw: unknown
  try {
    raw = JSON.parse(text)
  } catch {
    try {
      raw = text
        .split(/\r?\n/)
        .filter((line) => line.trim())
        .map((line) => JSON.parse(line))
    } catch {
      return invalid()
    }
  }
  const result: Entry[] = []
  function add(value: unknown, group?: unknown) {
    if (!object(value)) return invalid()
    const { id, memory } = value,
      namespace = value.namespace ?? group
    if (
      typeof namespace !== 'string' ||
      !idPattern.test(namespace) ||
      (group !== undefined && group !== namespace) ||
      typeof memory !== 'string' ||
      !memory.trim() ||
      (id !== undefined && (typeof id !== 'string' || !id.trim()))
    )
      return invalid()
    result.push(id ? { namespace, memory, id } : { namespace, memory })
  }
  function groupRows(group: unknown, key?: string) {
    const rows = object(group) ? (group.memories ?? group.records ?? group.items) : group
    const ns = object(group) ? (group.namespace ?? group.id ?? key) : key
    if (!Array.isArray(rows) || typeof ns !== 'string' || (key !== undefined && key !== ns))
      return invalid()
    rows.forEach((row) => add(row, ns))
  }
  if (object(raw) && (raw.namespaces || raw.groups)) {
    const groups = raw.namespaces ?? raw.groups
    if (Array.isArray(groups)) groups.forEach((group) => groupRows(group))
    else if (object(groups)) Object.entries(groups).forEach(([ns, g]) => groupRows(g, ns))
    else return invalid()
  } else if (object(raw) && Array.isArray(raw.memories))
    raw.memories.forEach((row) => add(row, raw.namespace))
  else if (Array.isArray(raw)) raw.forEach((row) => add(row))
  else add(raw)
  return result.length ? result : invalid()
}
const batchSize = 50
const rateLimitDelays = [1000, 3000, 10000]
function pause(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    signal.throwIfAborted()
    const abort = () => {
      clearTimeout(timer)
      reject(signal.reason)
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', abort)
      resolve()
    }, ms)
    signal.addEventListener('abort', abort, { once: true })
  })
}
export async function sendBatches(
  records: Entry[],
  preview: boolean,
  report: (n: number) => void,
  signal: AbortSignal,
) {
  const totals: Summary = { accepted: 0, skipped: 0 }
  let completed = 0
  async function send(batch: Entry[], attempt = 0): Promise<void> {
    signal.throwIfAborted()
    try {
      const response = await api<Summary>('import', { records: batch, preview }, 'POST', signal)
      totals.accepted += response.accepted
      totals.skipped += response.skipped
      completed += batch.length
      report(completed)
    } catch (error) {
      if (!(error instanceof Failure)) throw error
      if (error.key === 'limited' && attempt < rateLimitDelays.length) {
        await pause(rateLimitDelays[attempt], signal)
        return send(batch, attempt + 1)
      }
      if (error.key !== 'large' || batch.length === 1) throw error
      const middle = Math.floor(batch.length / 2)
      await send(batch.slice(0, middle))
      await send(batch.slice(middle))
    }
  }
  for (let i = 0; i < records.length; i += batchSize) await send(records.slice(i, i + batchSize))
  return totals
}
