import { useQuery } from '@tanstack/react-query'
import { useCallback } from 'react'
import { api } from './api'
import type { Lang, Meta } from './types'
import { useI18n } from '@/i18n'

export function useMeta() {
  return useQuery({ queryKey: ['meta'], queryFn: () => api.get<Meta>('/meta'), staleTime: 5 * 60_000 })
}

/** Label helpers that follow the current language. Fall back to the raw key while loading. */
export function useLabels() {
  const { data } = useMeta()
  const { lang, t } = useI18n()

  const country = useCallback(
    (iso3: string | null | undefined) => {
      if (!iso3) return '—'
      if (iso3 === 'WLD') return lang === 'it' ? 'Mondo' : 'World'
      if (iso3 === 'EU27') return lang === 'it' ? 'Unione Europea' : 'European Union'
      if (iso3 === 'EXTRA_EU') return lang === 'it' ? 'Extra-UE' : 'Extra-EU'
      const c = data?.countries.find((x) => x.iso3 === iso3)
      return c ? (lang === 'it' ? c.name_it : c.name_en) : iso3
    },
    [data, lang],
  )
  const pick = useCallback(
    (list: { key: string; it: string; en: string }[] | undefined, key: string | null | undefined) => {
      if (!key) return '—'
      const x = list?.find((v) => v.key === key)
      return x ? x[lang] : key
    },
    [lang],
  )
  // the publisher's own name where the kind does not say which honey it is
  const variety = useCallback((k: string | null | undefined, raw?: RawName) => {
    const own = ownHoneyName(k, raw)
    const kind = data?.varieties.find((v) => v.key === k)
    return own && ![kind?.it, kind?.en].some((x) => x && compact(x) === compact(own)) ? own : pick(data?.varieties, k)
  }, [data, pick])
  const priceType = useCallback((k: string | null | undefined) => pick(data?.price_types, k), [data, pick])
  const dataStatus = useCallback((k: string | null | undefined) => pick(data?.data_status, k), [data, pick])
  const reliability = useCallback((k: string | null | undefined) => pick(data?.reliability, k), [data, pick])
  // official documents: their kind, and who issued them (a country's two-letter code, or EU)
  const docType = useCallback((k: string) => {
    const name = t(`doc.${k}`)
    return name === `doc.${k}` ? k.replace(/_/g, ' ') : name
  }, [t])
  const issuer = useCallback((code: string) => {
    const name = t(`issuer.${code}`)
    if (name !== `issuer.${code}`) return name
    const c = data?.countries.find((x) => x.iso2 === code)
    return c ? (lang === 'it' ? c.name_it : c.name_en) : code
  }, [data, lang, t])
  return { country, variety, priceType, dataStatus, reliability, docType, issuer, meta: data }
}

/** A honey's name as its publisher writes it (a price series may hold more than one spelling). */
export type RawName = string | string[] | null | undefined
const compact = (s: string) => s.toLowerCase().replace(/\s+/g, '')

/** The publisher's own name of a honey whose kind does not say which one it is: a price list has several
 * of them side by side under "other" (Rododendro, Millefiori di Alta Montagna) or honeydew. '' for every
 * other kind. The same rule as `honey_name` in backend/paladex/reference/varieties.py. */
export function ownHoneyName(kind: string | null | undefined, raw: RawName): string {
  if (kind !== 'other' && kind !== 'honeydew') return ''
  return ([raw].flat()[0] ?? '').trim().replace(/^miele\s*[-–]\s*/i, '')
}

/** What tells two honeys apart when prices are listed: the kind, and the name where the kind is not enough. */
export function honeyKey(kind: string | null | undefined, raw: RawName): string {
  return `${kind}|${compact(ownHoneyName(kind, raw))}`
}

/** A data source's name in the interface language: its official English name in English
 * (`name_en`, sent by the API with every source), else the name as registered (Italian). */
export function sourceName(s: { name: string; name_en?: string | null } | null | undefined, lang: Lang): string {
  if (!s) return ''
  return (lang === 'en' && s.name_en) || s.name
}
