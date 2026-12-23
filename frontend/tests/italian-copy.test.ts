// Italian copy, review of 5 Nov 2026. The interface speaks to the owner with "tu" (Scegli, i tuoi
// fornitori, Clicca…); the Assistant page and one Quotes note used "voi" ("Che cosa volete sapere?",
// "La vostra domanda", "se attivate l'assistente"). Every Italian string must use one register.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { useI18n } from '@/i18n'
import { common } from '@/i18n/common'
import { render, text } from './helpers'

const pages = import.meta.glob<{ default: { it: Record<string, string> } }>('/src/i18n/pages/*.ts', { eager: true })
const italian: [string, string][] = [
  ...Object.entries(common.it),
  ...Object.entries(pages).flatMap(([path, mod]) => Object.entries(mod.default.it ?? {}).map(([k, v]) => [`${path}:${k}`, v] as [string, string])),
]

// Second person plural (verbs and possessives) that the rest of the interface never uses.
const VOI = /\b(volete|potete|dovete|avete|sapete|vostr[aoie]|Vostr[aoie]|fate|Fate|scegliete|Scegliete|scrivete|scrivetene|attivate|cliccate|Cliccate|aprite|Aprite|chiedete|Chiedete|premete|Premete|inserite le|provate|Provate)\b/

// 23 Dec 2026: "Altre 1 novità nella vista completa.", "il totale include 1 valori corretti a mano".
test('one thing reads in the singular', () => {
  const say = (key: string, n: number | string, lang: 'it' | 'en' = 'it') => {
    const Say = () => useI18n().t(key, { n })
    return text(render(createElement(Say), { lang }))
  }
  assert.equal(say('simple.changes.more', 3), 'Altre 3 novità nella vista completa.')
  assert.equal(say('simple.changes.more', 1), "Un'altra novità nella vista completa.")
  assert.equal(say('simple.changes.more', 1, 'en'), '1 more change in the full view.')
  assert.equal(say('corrections.badge.partOf', 1), 'il totale include 1 valore corretto a mano')
  assert.equal(say('quotes.list.drums', '1'), '1 fusto')                      // a number already written out
  assert.equal(say('trade.flows.partial', 1), 'Anno incompleto: 1 mese su 12 pubblicato.')
  assert.equal(say('trade.leaders.showLess', 1), 'Mostra i primi 1')           // no singular written: the usual text
})

test('the Italian interface addresses the reader in one register ("tu")', () => {
  assert.ok(italian.length > 500, 'dictionaries loaded')
  const offenders = italian.filter(([, v]) => VOI.test(v)).map(([k, v]) => `${k}: ${v.slice(0, 90)}`)
  assert.deepEqual(offenders, [])
})
