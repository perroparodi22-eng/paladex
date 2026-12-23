// What a page says before the server has answered (23 Dec 2026): "loading", never "no data", "0" or "never".
// (All pages but the world map, whose library needs a real browser.)
import assert from 'node:assert/strict'
import type { ReactNode } from 'react'
import { test } from 'node:test'
import { Route, Routes } from 'react-router-dom'
import { Shell } from '@/components/layout/Shell'
import { LeadersChart } from '@/components/trade/LeadersChart'
import Alerts from '@/pages/Alerts'
import Archive from '@/pages/Archive'
import Assistant from '@/pages/Assistant'
import Companies from '@/pages/Companies'
import CountryDetail from '@/pages/CountryDetail'
import Harvest from '@/pages/Harvest'
import News from '@/pages/News'
import Overview from '@/pages/Overview'
import Prices from '@/pages/Prices'
import Quotes from '@/pages/Quotes'
import Regulations from '@/pages/Regulations'
import SearchPage from '@/pages/Search'
import Sources from '@/pages/Sources'
import Trade from '@/pages/Trade'
import { render, text } from './helpers'

const PAGES: Record<string, ReactNode> = {
  '/': <Overview />, '/prezzi': <Prices />, '/notizie': <News />, '/commercio': <Trade />,
  '/aziende': <Companies />, '/fonti': <Sources />, '/cerca?q=acacia': <SearchPage />, '/raccolti': <Harvest />,
  '/normative': <Regulations />, '/offerte': <Quotes />, '/avvisi': <Alerts />, '/archivio': <Archive />, '/assistente': <Assistant />,
}
// "Nessun…", "mai", "non ancora…", "· 0"; and in the texts that explain a page, what these words may say.
const CLAIM = /\bnessun\w*\b|\bmai\b|\bnon ancora\b|· 0\b/gi
const EXPLANATIONS = [
  'Un valore mancante non viene mai stimato', 'tipi di prezzo diversi non vengono mai mescolati', 'nessuna azienda è dedotta',
  'mai come classifica', 'Lo stesso fatto non viene mai segnalato due volte', 'non vengono mai corretti o nascosti',
]

for (const [url, page] of Object.entries({ ...PAGES, '/paesi/ITA': <Routes><Route path="/paesi/:iso3" element={<CountryDetail />} /></Routes> })) {
  test(`${url}: nothing is said to be missing while it is loading`, () => {
    let said = text(render(<Shell>{page}</Shell>, { url }))
    assert.match(said, /Caricamento…/)
    for (const e of EXPLANATIONS) said = said.replaceAll(e, '')
    assert.deepEqual([...said.matchAll(CLAIM)].map((m) => said.slice(Math.max(0, m.index - 40), m.index + 40)), [])
  })
}

test('the chart of the largest exporters says "no data" only once it knows', () => {
  const chart = (isLoading: boolean) => text(render(
    <LeadersChart flow="export" onFlow={() => {}} data={undefined} isLoading={isLoading} metric="volume" year={2024} />))
  assert.match(chart(true), /Caricamento…$/)
  assert.match(chart(false), /Dato non disponibile$/)
})
