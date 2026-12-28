import { createRoot } from 'react-dom/client'
import { useEffect, useState } from 'react'
import { QueryClient, QueryClientProvider, useQueryClient } from '@tanstack/react-query'
import {
  Activity,
  ArrowDownToLine,
  ArrowUpFromLine,
  BookOpenText,
  Boxes,
  Cable,
  CircleAlert,
  FolderOpen,
  HardDrive,
  History,
  KeyRound,
  Languages,
  LayoutDashboard,
  Menu,
  Plus,
  RefreshCw,
} from 'lucide-react'
import { date, locale, num, switchLocale, t } from './i18n'
import { idPattern, Load, total, useGet, useSpaces } from './shared'
import { Memories, Namespaces } from './Library'
import { Connect, Tokens, useTokens } from './Tokens'
import { status } from './access'
import { Settings } from './Settings'
import { Audit, Backup, Exports, Imports } from './Data'
import { version } from '../package.json'
import mark from './mark.svg'
import './style.css'

const pages = {
  overview: LayoutDashboard,
  memories: BookOpenText,
  namespaces: FolderOpen,
  tokens: KeyRound,
  connect: Cable,
  exports: ArrowDownToLine,
  imports: ArrowUpFromLine,
  backup: HardDrive,
  audit: History,
  settings: Boxes,
}
type Page = keyof typeof pages
const useHealth = () =>
  useGet<{
    ready: boolean
    llm?: { model: string }
    embedding?: { model: string; dimensions: number | null }
  }>('status', 30000)
function Overview() {
  const spaces = useSpaces(),
    tokens = useTokens(),
    health = useHealth()
  return (
    <>
      <section className="stats">
        <Load q={spaces}>
          {({ namespaces }) => (
            <>
              <a href="#memories">
                {t('total')}
                <strong>{num(total(namespaces))}</strong>
              </a>
              <a href="#namespaces">
                {t('namespaces')}
                <strong>{num(namespaces.length)}</strong>
              </a>
            </>
          )}
        </Load>
        <Load q={tokens}>
          {({ tokens }) => (
            <a href="#tokens">
              {t('activeTokens')}
              <strong>{num(tokens.filter((v) => ['active', 'soon'].includes(status(v))).length)}</strong>
            </a>
          )}
        </Load>
      </section>
      <section>
        <header>
          <h2>{t('recent')}</h2>
          <a href="#namespaces">
            <Plus />
            {t('namespaces')}
          </a>
        </header>
        <Load q={spaces}>
          {({ namespaces }) =>
            namespaces.length ? (
              [...namespaces]
                .sort((a, b) => b.updated_at - a.updated_at)
                .slice(0, 6)
                .map((s) => (
                  <a className="entry" key={s.id} href={`#memories/${s.id}`}>
                    <FolderOpen />
                    <span>
                      {s.display_name || s.id}
                      <small>
                        {s.id}
                        {s.archived ? ` · ${t('archived')}` : ''}
                      </small>
                    </span>
                    <small>{date(s.updated_at)}</small>
                    <strong>{num(s.count)}</strong>
                  </a>
                ))
            ) : (
              <a className="entry" href="#memories/personal">
                <BookOpenText />
                {t('newMemory')}
              </a>
            )
          }
        </Load>
      </section>
      <section>
        <header>
          <h2>{t('models')}</h2>
          <a href="#settings">{t('settings')}</a>
        </header>
        <Load q={health}>
          {(data) => (
            <div className="grid">
              <div>
                {t('chat')}
                <h3>{data.llm?.model || '—'}</h3>
              </div>
              <div>
                {t('embedding')}
                <h3>
                  {data.embedding?.model || '—'}{' '}
                  {data.embedding?.dimensions && `(${num(data.embedding.dimensions)}d)`}
                </h3>
              </div>
            </div>
          )}
        </Load>
      </section>
    </>
  )
}
function App() {
  const [hash, route] = useState(location.hash),
    [language, setLanguage] = useState(locale),
    [open, toggle] = useState(false)
  const client = useQueryClient(),
    health = useHealth()
  const ready = health.isSuccess && health.data.ready
  const [key, param = ''] = hash.slice(1).split('/')
  const page: Page = Object.hasOwn(pages, key) ? (key as Page) : 'overview'
  const ns = idPattern.test(param) ? param : ''
  useEffect(() => {
    const change = () => {
      route(location.hash)
      toggle(false)
      window.scrollTo(0, 0)
    }
    window.addEventListener('hashchange', change)
    return () => window.removeEventListener('hashchange', change)
  }, [])
  useEffect(() => {
    document.documentElement.lang = language
    document.title = `${t(page)} · ${t('brand')}`
  }, [language, page])
  const views = {
    overview: <Overview />,
    namespaces: <Namespaces />,
    memories: <Memories namespace={ns || 'personal'} />,
    tokens: <Tokens />,
    connect: <Connect id={param} />,
    exports: <Exports id={ns} />,
    imports: <Imports />,
    backup: <Backup />,
    settings: <Settings />,
    audit: <Audit />,
  }
  return (
    <>
      <aside className={open ? 'open' : ''}>
        <div className="brand">
          <img src={mark} alt="" />
          {t('brand')}
          <button aria-label={t('menu')} aria-expanded={open} onClick={() => toggle(!open)}>
            <Menu />
          </button>
        </div>
        <nav>
          {(Object.keys(pages) as Page[]).map((k) => {
            const Icon = pages[k]
            return (
              <a
                key={k}
                href={'#' + k}
                onClick={() => toggle(false)}
                aria-current={page === k ? 'page' : undefined}
              >
                <Icon />
                {t(k)}
              </a>
            )
          })}
        </nav>
        <small>
          {t('powered')}
          <br />v{version}
        </small>
      </aside>
      <main>
        <header className="top">
          <h1>{t(page)}</h1>
          <div className="row">
            <a href="#settings" className={ready ? 'ready' : 'muted'}>
              {ready ? <Activity /> : <CircleAlert />}
              {t(health.isPending ? 'loading' : ready ? 'online' : 'offline')}
            </a>
            <button aria-label={t('refresh')} onClick={() => void client.invalidateQueries()}>
              <RefreshCw />
            </button>
            <button onClick={() => setLanguage(switchLocale())}>
              <Languages />
              {t('lang')}
            </button>
          </div>
        </header>
        <div key={hash}>{views[page]}</div>
      </main>
    </>
  )
}
const client = new QueryClient({
  defaultOptions: {
    queries: { retry: false, staleTime: 10000, refetchOnWindowFocus: false },
    mutations: { retry: false, networkMode: 'always' },
  },
})
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={client}>
    <App />
  </QueryClientProvider>,
)
