import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import clsx from 'clsx'
import {
  Archive, BarChart3, Bell, Bot, Building2, ChevronDown, CloudSun, Database, FileText, Globe2, LayoutDashboard,
  Menu, MoreHorizontal, Newspaper, RefreshCw, Scale, Search, Ship, WifiOff, X,
} from 'lucide-react'
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { NavLink, useLocation, useNavigate, useNavigationType } from 'react-router-dom'
import { useI18n } from '@/i18n'
import { api } from '@/lib/api'
import { useCollectStatus, useFollowCollection } from '@/lib/collect'
import { fmtAgo } from '@/lib/format'
import { isMirror } from '@/lib/mirror'
import type { CollectState, SourceInfo } from '@/lib/types'
import { useView } from '@/lib/view'
import { FirstRunBanner } from './FirstRunBanner'
import { MirrorStrip, mirrorHidesRoute, NotInCopy } from './MirrorStrip'
import { AlertBell } from '@/components/alerts/AlertBell'
import { ViewSwitch } from '@/components/simple/ViewSwitch'

interface NavItem { to: string; key: string; icon: ReactNode; end?: boolean }

const NAV: { section: string; items: NavItem[] }[] = [
  {
    section: 'nav.section.market',
    items: [
      { to: '/', key: 'nav.overview', icon: <LayoutDashboard size={19} />, end: true },
      { to: '/prezzi', key: 'nav.prices', icon: <BarChart3 size={19} /> },
      { to: '/notizie', key: 'nav.news', icon: <Newspaper size={19} /> },
      { to: '/paesi', key: 'nav.countries', icon: <Globe2 size={19} /> },
      { to: '/commercio', key: 'nav.trade', icon: <Ship size={19} /> },
      { to: '/aziende', key: 'nav.companies', icon: <Building2 size={19} /> },
      { to: '/raccolti', key: 'nav.harvest', icon: <CloudSun size={19} /> },
      { to: '/normative', key: 'nav.regulations', icon: <Scale size={19} /> },
    ],
  },
  {
    section: 'nav.section.business',
    items: [
      { to: '/offerte', key: 'nav.quotes', icon: <FileText size={19} /> },
      { to: '/avvisi', key: 'nav.alerts', icon: <Bell size={19} /> },
      { to: '/archivio', key: 'nav.archive', icon: <Archive size={19} /> },
      { to: '/assistente', key: 'nav.assistant', icon: <Bot size={19} /> },
    ],
  },
  {
    section: 'nav.section.system',
    items: [{ to: '/fonti', key: 'nav.sources', icon: <Database size={19} /> }],
  },
]

/** Simple view: the main entries, in this order; every other entry goes under "Altro". */
export const SIMPLE_MAIN_ROUTES = ['/', '/prezzi', '/paesi', '/notizie', '/offerte']

const routeActive = (pathname: string, item: NavItem) =>
  item.end ? pathname === item.to : pathname === item.to || pathname.startsWith(`${item.to}/`)

function NavItemLink({ item }: { item: NavItem }) {
  const { t } = useI18n()
  return (
    <NavLink
      to={item.to}
      end={item.end}
      className={({ isActive }) =>
        clsx(
          'flex items-center gap-3 px-5 py-2.5 text-[0.95rem] border-l-[3px] transition-colors',
          isActive ? 'bg-forest-800 border-gold text-ivory' : 'border-transparent text-forest-100/85 hover:bg-forest-800/60 hover:text-ivory',
        )
      }
    >
      <span className="opacity-90">{item.icon}</span>
      <span>{t(item.key)}</span>
    </NavLink>
  )
}

/** Simple view menu: the five main entries in larger type, then "Altro" (closed unless the page
 * shown is one of its entries). */
function SimpleNav() {
  const { t } = useI18n()
  const { pathname } = useLocation()
  const all = NAV.flatMap((g) => g.items).filter((i) => !mirrorHidesRoute(i.to))
  const main = SIMPLE_MAIN_ROUTES.map((to) => all.find((i) => i.to === to)).filter((i): i is NavItem => Boolean(i))
  const rest = all.filter((i) => !SIMPLE_MAIN_ROUTES.includes(i.to))
  const restActive = rest.some((i) => routeActive(pathname, i))
  const [moreOpen, setMoreOpen] = useState(restActive)
  useEffect(() => { if (restActive) setMoreOpen(true) }, [restActive])
  return (
    <nav className="flex-1 overflow-y-auto py-3" data-menu="simple">
      <div className="mb-3 [&_a]:py-3 [&_a]:text-[1.05rem]">
        {main.map((item) => <NavItemLink key={item.to} item={item} />)}
      </div>
      {rest.length > 0 && (
        <div className="border-t border-forest-700/60 pt-2">
          <button type="button" onClick={() => setMoreOpen((v) => !v)} aria-expanded={moreOpen} aria-controls="menu-more"
            className="flex w-full items-center gap-3 px-5 py-2.5 text-left text-[0.95rem] text-forest-100/85 hover:bg-forest-800/60 hover:text-ivory border-l-[3px] border-transparent">
            <span className="opacity-90"><MoreHorizontal size={19} /></span>
            <span className="flex-1">{t('simple.menu.more')}</span>
            <ChevronDown size={16} className={clsx('transition-transform', moreOpen && 'rotate-180')} aria-hidden />
          </button>
          {moreOpen && <div id="menu-more">{rest.map((item) => <NavItemLink key={item.to} item={item} />)}</div>}
        </div>
      )}
    </nav>
  )
}

function Sidebar({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t } = useI18n()
  const { simple } = useView()
  // Phones: when the menu opens, keyboard focus moves into it (onto its close button). Deferred: the
  // menu's visibility transition still reads "hidden" at its first instant, which would ignore focus().
  const closeButton = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (!open) return
    const id = window.setTimeout(() => closeButton.current?.focus(), 50)
    return () => window.clearTimeout(id)
  }, [open])
  // The read-only online copy lists only what it contains (lib/mirror.ts); empty groups go too.
  const groups = NAV.map((g) => ({ ...g, items: g.items.filter((i) => !mirrorHidesRoute(i.to)) })).filter((g) => g.items.length > 0)
  return (
    <aside
      id="app-menu"
      className={clsx(
        'w-[264px] shrink-0 bg-forest-900 text-ivory flex flex-col h-screen sticky top-0',
        // Below md (phones): a menu that slides in over the page from the top-bar button.
        'max-md:fixed max-md:inset-y-0 max-md:left-0 max-md:z-[1100] max-md:h-auto max-md:transition-[transform,visibility] max-md:duration-200',
        open ? 'max-md:shadow-2xl' : 'max-md:invisible max-md:-translate-x-full',
      )}
    >
      <div className="px-5 pt-5 pb-4 border-b border-forest-700/60">
        <div className="flex items-center gap-3">
          <svg viewBox="0 0 40 40" className="h-9 w-9 shrink-0" aria-hidden>
            <path d="M20 3 35 11.5v17L20 37 5 28.5v-17z" fill="none" stroke="#C9A85A" strokeWidth="2.2" />
            <path d="M20 11 28 15.5v9L20 29l-8-4.5v-9z" fill="#C9A85A" opacity=".18" stroke="#C9A85A" strokeWidth="1" />
          </svg>
          <div className="leading-tight">
            <div className="font-serif text-[1.15rem] font-semibold tracking-wide">{t('app.name')}</div>
            <div className="text-[0.7rem] uppercase tracking-[0.2em] text-gold-light">{t('app.subtitle')}</div>
          </div>
          <button ref={closeButton} type="button" onClick={onClose} aria-label={t('mirror.closeMenu')}
            className="md:hidden ml-auto -mr-2 inline-flex h-10 w-10 items-center justify-center rounded-sm text-forest-100 hover:bg-forest-800 hover:text-ivory">
            <X size={22} />
          </button>
        </div>
        <div className="mt-2 text-[0.68rem] text-forest-300 tracking-wide">{t('app.heritage')}</div>
      </div>
      {simple ? <SimpleNav /> : (
        <nav className="flex-1 overflow-y-auto py-3">
          {groups.map((group) => (
            <div key={group.section} className="mb-3">
              <div className="px-5 py-1.5 text-[0.66rem] uppercase tracking-[0.18em] text-forest-300/80">{t(group.section)}</div>
              {group.items.map((item) => <NavItemLink key={item.to} item={item} />)}
            </div>
          ))}
        </nav>
      )}
      <LanguageSwitch />
    </aside>
  )
}

function LanguageSwitch() {
  const { lang, setLang, t } = useI18n()
  return (
    <div className="px-5 py-4 border-t border-forest-700/60 flex items-center justify-between">
      <span className="text-[0.72rem] uppercase tracking-[0.16em] text-forest-300">{t('ui.language')}</span>
      <div className="flex border border-forest-600 rounded-sm overflow-hidden">
        {(['it', 'en'] as const).map((l) => (
          <button
            key={l}
            onClick={() => setLang(l)}
            className={clsx('px-3 py-1 text-sm font-medium', lang === l ? 'bg-gold text-forest-950' : 'text-forest-100 hover:bg-forest-800')}
            aria-pressed={lang === l}
          >
            {l.toUpperCase()}
          </button>
        ))}
      </div>
    </div>
  )
}

function TopBar({ onMenu, menuOpen }: { onMenu: () => void; menuOpen: boolean }) {
  const { t } = useI18n()
  const mirror = isMirror()   // read-only online copy: no search, no collection, no alerts
  const navigate = useNavigate()
  const location = useLocation()
  const qc = useQueryClient()
  const [q, setQ] = useState('')
  const [online, setOnline] = useState(typeof navigator === 'undefined' ? true : navigator.onLine)

  useEffect(() => {
    const on = () => setOnline(true)
    const off = () => setOnline(false)
    window.addEventListener('online', on)
    window.addEventListener('offline', off)
    return () => {
      window.removeEventListener('online', on)
      window.removeEventListener('offline', off)
    }
  }, [])

  const status = useCollectStatus()
  useFollowCollection(status.data)
  const sources = useQuery({ queryKey: ['sources'], queryFn: () => api.get<{ sources: SourceInfo[] }>('/sources'), refetchInterval: 60000 })
  const settings = useQuery({ queryKey: ['settings'], queryFn: () => api.get<{ show_demo: boolean }>('/settings') })

  const running = status.data?.running ?? false
  const refresh = useMutation({
    mutationFn: () => api.post('/collect', {}),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['collect-status'] }),
  })

  const lastCheck = sources.data && (sources.data.sources.map((s) => s.last_run_at).filter(Boolean).sort().at(-1) ?? null)

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (q.trim()) navigate(`/cerca?q=${encodeURIComponent(q.trim())}`)
  }

  useEffect(() => {
    if (!location.pathname.startsWith('/cerca')) setQ('')
  }, [location.pathname])

  return (
    <div className="sticky top-0 z-[1000] bg-paper/95 backdrop-blur border-b border-line">
      {mirror && <MirrorStrip />}
      {settings.data?.show_demo && (
        <div className="bg-[#9A2A17] text-white text-center text-[0.78rem] tracking-[0.14em] py-1 font-semibold">{t('top.demoOn')}</div>
      )}
      <div className="flex items-center gap-2 sm:gap-4 px-3 sm:px-4 md:px-8 h-[56px] md:h-[64px]">
        <button type="button" onClick={onMenu} aria-label={t('mirror.menu')} aria-controls="app-menu" aria-expanded={menuOpen}
          className="md:hidden -ml-1 inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-sm text-forest-800 hover:bg-forest-50">
          <Menu size={22} />
        </button>
        {mirror && (
          <div className="md:hidden min-w-0 leading-tight">
            <div className="font-serif text-[1.05rem] font-semibold text-forest-900 truncate">{t('app.name')}</div>
            <div className="text-[0.62rem] uppercase tracking-[0.18em] text-gold-dark truncate">{t('app.subtitle')}</div>
          </div>
        )}
        {!mirror && (
          <form onSubmit={submit} className="flex-1 min-w-0 max-w-xl relative">
            <Search size={18} className="absolute left-3 top-1/2 -translate-y-1/2 text-muted" />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder={t('top.search')}
              className="field !pl-10 !py-2.5 bg-white"
              aria-label={t('ui.search')}
            />
          </form>
        )}
        <div className="flex items-center gap-2 sm:gap-4 ml-auto">
          {/* "Vista: Semplice | Completa": in the bar from tablet width up, and on the phone copy (its
              bar has room); on a computer's narrow window it sits just under the bar (Shell). */}
          <ViewSwitch className={mirror ? undefined : 'max-sm:hidden'} />
          {!online && (
            <span className="flex items-center gap-1.5 text-sm text-warn" title={t('top.offline')}><WifiOff size={16} /> <span className="hidden sm:inline">{t('top.offline')}</span></span>
          )}
          <LastCheck state={status.data} lastCheck={lastCheck} />
          {!mirror && <AlertBell />}
          {!mirror && (
            <button className="btn-primary max-sm:!px-3" onClick={() => refresh.mutate()} disabled={running || refresh.isPending || !online}
              title={running ? t('top.refreshing') : t('top.refresh')}>
              <RefreshCw size={16} className={clsx(running && 'animate-spin')} />
              <span className="max-sm:sr-only">{running ? t('top.refreshing') : t('top.refresh')}</span>
            </button>
          )}
        </div>
      </div>
      {!mirror && <FirstRunBanner status={status.data} />}
    </div>
  )
}

/** "Aggiornamento: 34 di 242 fonti" while sources are being read, then "Ultimo controllo: 5 minuti fa";
 *  when some sources were not read lately (the app was open for a short time), how many were.
 *  `lastCheck` undefined: not known yet, so nothing is said; null: never. */
export function LastCheck({ state, lastCheck }: { state: CollectState | undefined; lastCheck: string | null | undefined }) {
  const { t, lang } = useI18n()
  const c = state?.coverage
  if (!state?.running && lastCheck === undefined) return null
  return (
    <span className="text-sm text-muted hidden md:inline">
      {state?.running && state.total > 1 ? t('top.progress', { done: state.done, total: state.total }) : (
        <>
          {t('top.lastUpdate')}: <span className="text-charcoal-soft">{lastCheck ? fmtAgo(lastCheck, lang) : t('top.never')}</span>
          {c && lastCheck && c.read < c.sources && (
            <span title={t('top.coverageHint', { ...c })}> · {t('top.coverage', { ...c })}</span>
          )}
        </>
      )}
    </span>
  )
}

/** Attribution required by the sources' terms (FAOSTAT/Eurostat CC BY 4.0, GDELT citation, NASS API notice). */
function AttributionFooter() {
  const { t } = useI18n()
  return (
    <footer className="px-4 md:px-8 py-4 border-t border-line text-[0.75rem] leading-relaxed text-muted max-w-[1600px]">
      <span className="font-medium text-charcoal-soft">{t('footer.sources')}</span>{' '}
      USDA AMS · USDA FAS · USDA NASS · Eurostat (CC BY 4.0) · European Commission · UN Comtrade · FAOSTAT (CC BY 4.0) ·
      ECB · The GDELT Project (gdeltproject.org) · Osservatorio Nazionale Miele · ISMEA · CCIAA Cuneo · CCIAA Arezzo-Siena ·
      Federal Register · EUR-Lex. {t('footer.nass')} {isMirror() ? t('mirror.footer') : t('footer.private')}
    </footer>
  )
}

export function Shell({ children }: { children: ReactNode }) {
  // Phones (below md): the menu slides in over the page; any navigation or Esc closes it.
  const [menuOpen, setMenuOpen] = useState(false)
  // Closing with Esc, the close button or the backdrop gives focus back to the menu button.
  const opener = useRef<HTMLElement | null>(null)
  const openMenu = () => {
    opener.current = document.activeElement as HTMLElement | null
    setMenuOpen(true)
  }
  const closeMenu = () => {
    setMenuOpen(false)
    opener.current?.focus?.()
  }
  const location = useLocation()
  useEffect(() => setMenuOpen(false), [location.key])
  // A link to another page opens it at the top (a page already in memory used to open at the
  // previous page's scroll position). Back / forward keep the browser's own remembered position.
  const navType = useNavigationType()
  useEffect(() => {
    if (navType !== 'POP' && !location.hash) window.scrollTo(0, 0)
  }, [location.pathname])   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!menuOpen) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') closeMenu() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [menuOpen])

  return (
    <div className="flex min-h-screen">
      <Sidebar open={menuOpen} onClose={closeMenu} />
      {menuOpen && <div className="md:hidden fixed inset-0 z-[1090] bg-forest-950/50" onClick={closeMenu} aria-hidden />}
      <div className="flex-1 min-w-0 flex flex-col">
        <TopBar onMenu={openMenu} menuOpen={menuOpen} />
        {!isMirror() && (
          <div className="sm:hidden flex justify-end border-b border-line-soft bg-paper px-4 py-2">
            <ViewSwitch label="always" />
          </div>
        )}
        <main className="flex-1 px-4 py-5 md:px-8 md:py-7 max-w-[1600px] w-full min-w-0">
          {mirrorHidesRoute(location.pathname) ? <NotInCopy /> : children}
        </main>
        <AttributionFooter />
      </div>
    </div>
  )
}
