// The update in progress, as the page shows it (review of 23 Dec 2026): how many sources have been
// read, pages that follow it while it goes on, and an honest "last check" when only some were read.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { LastCheck } from '@/components/layout/Shell'
import { SourceGroups, type RowState } from '@/components/sources/SourceGroups'
import { pageIsBehind, sourceTurn } from '@/lib/collect'
import type { CollectState, SourceInfo } from '@/lib/types'
import { render, text } from './helpers'

const state = (o: Partial<CollectState> = {}): CollectState => (
  { running: false, started_at: null, finished_at: null, keys: null, done: 0, total: 0, current: null, ...o })
const running = (o: Partial<CollectState> = {}) => state({ running: true, started_at: '2026-12-23T08:00:00.5', total: 242, ...o })
const source = (key: string, o: Partial<SourceInfo> = {}): SourceInfo => ({
  key, name: key, publisher: null, reliability: 'official', homepage: null, kind: 'api', category: 'prices', country_iso3: null,
  expected_update: null, expected_max_age_days: null, terms_note: null, enabled: true, requires_key: null, key_missing: false,
  last_run_at: '2026-12-22T08:00:00', last_run_status: 'success', last_success_at: null, last_new_data_at: null,
  latest_published_at: null, latest_period_label: null, hours_since_check: null,
  freshness: { status: 'current', age_days: 1, reference_date: null }, counts: {}, ...o,
})
const top = (s: CollectState | undefined, lang: 'it' | 'en' = 'it') =>
  text(render(<LastCheck state={s} lastCheck={new Date(Date.now() - 5 * 60_000).toISOString()} />, { lang }))

test('the top bar counts the sources while they are being read', () => {
  assert.equal(top(running({ done: 34 })), 'Aggiornamento: 34 di 242 fonti')
  assert.equal(top(running({ done: 34 }), 'en'), 'Updating: 34 of 242 sources')
  // one source updated by hand: nothing to count
  assert.match(top(running({ total: 1, keys: ['ecb_fx'] })), /^Ultimo controllo: 5 minuti fa/)
})

test('"last check" says so when only some of the sources were read lately', () => {
  const day = { sources: 242, hours: 24 }
  assert.equal(top(state({ coverage: { read: 242, ...day } })), 'Ultimo controllo: 5 minuti fa')
  assert.equal(top(state({ coverage: { read: 61, ...day } })), 'Ultimo controllo: 5 minuti fa · 61 fonti su 242')
  assert.match(render(<LastCheck state={state({ coverage: { read: 61, ...day } })} lastCheck="2026-12-23T08:00:00" />),
    /title="Nelle ultime 24 ore Paladex ha controllato 61 fonti su 242\. Le altre/)
  assert.equal(top(undefined), 'Ultimo controllo: 5 minuti fa', 'the status is still loading')
  assert.equal(text(render(<LastCheck state={undefined} lastCheck={null} />)), 'Ultimo controllo: mai')
  assert.equal(text(render(<LastCheck state={undefined} lastCheck={undefined} />)), '', 'nothing is known yet: not "never"')
})

test('the open page is reloaded once a minute during an update, and when it ends', () => {
  const page = { done: 10, finished_at: null, at: 1_000_000 }
  assert.equal(pageIsBehind(page, running({ done: 12 }), page.at + 30_000), false, 'not at every source')
  assert.equal(pageIsBehind(page, running({ done: 12 }), page.at + 60_000), true)
  assert.equal(pageIsBehind(page, running({ done: 10 }), page.at + 600_000), false, 'nothing new was read')
  assert.equal(pageIsBehind(page, state({ done: 12, finished_at: '2026-12-23T08:10:00' }), page.at + 1000), true)
  // an update of a few seconds, started and ended between two looks at the status
  const before = { done: 242, finished_at: '2026-12-23T08:10:00', at: page.at }
  assert.equal(pageIsBehind(before, state({ done: 242, finished_at: '2026-12-23T08:10:00' }), page.at + 900_000), false)
  assert.equal(pageIsBehind(before, state({ done: 1, finished_at: '2026-12-23T08:15:02' }), page.at + 1000), true)
})

test('a source is "being read" or "waiting" only in its own turn', () => {
  const s = source('ismea')
  assert.equal(sourceTurn(s, state()), null)
  assert.equal(sourceTurn(s, running({ current: 'ismea' })), 'reading')
  assert.equal(sourceTurn(s, running({ current: 'ecb_fx' })), 'waiting')
  assert.equal(sourceTurn(s, running({ keys: ['ecb_fx'], current: 'ecb_fx' })), null, 'not part of this update')
  assert.equal(sourceTurn(source('ismea', { last_run_at: '2026-12-23T08:03:00' }), running()), null, 'already read')
  assert.equal(sourceTurn(source('ismea', { last_run_at: null }), running()), 'waiting', 'never read before')
  assert.equal(sourceTurn(source('ismea', { enabled: false }), running()), null, 'switched off')
})

test('the rows of the sources page: one is being read, the others wait', () => {
  const row: RowState = {
    expanded: new Set(), toggleExpanded: () => {}, highlighted: null, collect: running({ current: 'one' }), pendingKey: null,
    onUpdate: () => {}, onToggle: () => {}, keyInfo: () => undefined, lastError: () => undefined,
  }
  const done = source('three', { last_run_at: '2026-12-23T08:03:00' })
  const rows = render(<SourceGroups sources={[source('one'), source('two'), done]} state={row} />).split('<li').slice(1).map(text)
  assert.equal(rows.length, 3)
  assert.match(rows[0], /In corso…/)
  assert.match(rows[1], /In attesa…/)
  assert.match(rows[1], /Riuscito/, 'its last result stays on screen')
  assert.match(rows[2], /Aggiorna ora/)
})
