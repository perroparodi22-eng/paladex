// FE-3: "Serie di prezzi disponibili" links must name a price type the series really has, or the
// price page opens on wholesale and shows "Nessun dato" for an origin that only has, e.g., unit values.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { ResultGroup, priceHitTarget } from '@/components/search/SearchResults'
import type { PriceHit, RegulationHit, SearchGroup } from '@/components/search/types'
import { hrefs, newQueryClient, render, text } from './helpers'

const hit = (o: Partial<PriceHit>): PriceHit => ({
  origin_iso3: 'MEX', origin_name_it: 'Messico', origin_name_en: 'Mexico', variety: 'unspecified', variety_it: 'Non specificata',
  variety_en: 'Unspecified', price_types: ['import_unit_value'], observations: 12, sources: 1, latest_period_end: '2026-08-31',
  latest_period_label: '2026-08', is_demo: false, target: '/prezzi?origin=MEX&variety=unspecified', external: false, ...o,
})

test('a series with only unit values opens the unit-value type', () => {
  const group = { key: 'prices', items: [hit({})], total: 1, see_all: null } as SearchGroup
  const links = hrefs(render(<ResultGroup group={group} query="messico" />, { url: '/cerca?q=messico' }))
  const link = links.find((h) => h.startsWith('/prezzi'))
  assert.ok(link, 'price result link rendered')
  assert.equal(new URLSearchParams(link.split('?')[1]).get('price_type'), 'import_unit_value')
})

test('the type picked is the first one a bulk buyer cares about', () => {
  const to = priceHitTarget(hit({ price_types: ['producer', 'import_unit_value', 'wholesale_bulk'] }))
  assert.equal(new URLSearchParams(to.split('?')[1]).get('price_type'), 'wholesale_bulk')
  assert.equal(new URLSearchParams(to.split('?')[1]).get('origin'), 'MEX')
})

test('a link that already names a type, or a hit without types, is left alone', () => {
  assert.equal(priceHitTarget(hit({ target: '/prezzi?origin=MEX&price_type=producer' })), '/prezzi?origin=MEX&price_type=producer')
  assert.equal(priceHitTarget(hit({ target: '/prezzi?tipo=producer' })), '/prezzi?tipo=producer')
  assert.equal(priceHitTarget(hit({ price_types: [] })), '/prezzi?origin=MEX&variety=unspecified')
  assert.equal(priceHitTarget(hit({ target: '/prezzi', price_types: ['retail'] })), '/prezzi?price_type=retail')
})

// Review of 5 Nov 2026: a series with a single observation read "1 osservazioni".
test('one observation is singular', () => {
  const group = (n: number) => ({ key: 'prices', items: [hit({ observations: n })], total: 1, see_all: null } as SearchGroup)
  assert.match(text(render(<ResultGroup group={group(1)} query="messico" />, { url: '/cerca?q=messico' })), /· 1 osservazione ·/)
  assert.match(text(render(<ResultGroup group={group(1339)} query="messico" />, { url: '/cerca?q=messico' })), /· 1\.339 osservazioni ·/)
  assert.match(text(render(<ResultGroup group={group(1)} query="mexico" />, { url: '/cerca?q=mexico', lang: 'en' })), /· 1 observation ·/)
})

// 23 Dec 2026: "price floor" on an Italian page, "food_safety_notification" on a country's, "BR" for Brazil.
test('an official document says what it is and who issued it, in the reader\'s language', () => {
  const qc = newQueryClient()
  qc.setQueryData(['meta'], { countries: [{ iso3: 'BRA', iso2: 'BR', name_it: 'Brasile', name_en: 'Brazil' }] })
  const doc = (doc_type: string, jurisdiction: string) => ({
    id: 1, title: 'Portaria', reference: 'DOU-1', jurisdiction, doc_type, status: null, published_at: null, effective_date: null,
    url: 'https://www.gov.br/', summary_it: null, summary_en: null, summary_is_ai: false, source: null, is_demo: false,
    target: '/normative', external: true,
  }) as RegulationHit
  const shown = (hit: RegulationHit, lang: 'it' | 'en') => text(render(
    <ResultGroup group={{ key: 'regulations', items: [hit], total: 1, see_all: null } as SearchGroup} query="miele" />, { qc, lang }))
  assert.match(shown(doc('price_floor', 'BR'), 'it'), /Brasile Prezzo minimo all’esportazione · DOU-1/)
  assert.match(shown(doc('price_floor', 'BR'), 'en'), /Brazil Minimum export price · DOU-1/)
  assert.match(shown(doc('food_safety_notification', 'EU'), 'it'), /UE Allerta alimentare RASFF · DOU-1/)
  assert.match(shown(doc('new_kind', 'XX'), 'it'), /XX new kind · DOU-1/)      // never seen before: readable all the same
})
