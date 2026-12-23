// The collection in progress (GET /collect/status), and the pages that follow it.
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { api } from './api'
import type { CollectState, SourceInfo } from './types'

export function useCollectStatus() {
  return useQuery({
    queryKey: ['collect-status'],
    queryFn: () => api.get<CollectState>('/collect/status'),
    refetchInterval: (query) => (query.state.data?.running ? 3000 : 30000),
  })
}

/** What the open page shows: the collection's progress when its data was last loaded. */
export interface PageData { done: number; finished_at: string | null; at: number }

const REFRESH_EVERY_MS = 60_000

/** Is there something newer to show? Once a minute while sources are being read, and when the
 *  collection ends (also one so short that it started and ended between two looks at the status). */
export function pageIsBehind(page: PageData, state: CollectState, now: number): boolean {
  if (state.finished_at !== page.finished_at) return true
  return state.running && state.done !== page.done && now - page.at >= REFRESH_EVERY_MS
}

/** Reloads the open page's data as a collection goes on. Used once, by the page frame (Shell). */
export function useFollowCollection(state: CollectState | undefined): void {
  const qc = useQueryClient()
  const page = useRef<PageData | null>(null)
  useEffect(() => {
    if (!state) return
    const now = Date.now()
    const behind = page.current !== null && pageIsBehind(page.current, state, now)
    if (page.current !== null && !behind) return
    page.current = { done: state.done, finished_at: state.finished_at, at: now }
    if (behind) qc.invalidateQueries()
  }, [state, qc])
}

export type SourceTurn = 'reading' | 'waiting' | null

/** Where one source stands in the collection in progress; null: not part of it, or already read. */
export function sourceTurn(s: SourceInfo, state: CollectState | undefined): SourceTurn {
  if (!state?.running || !s.enabled || s.kind === 'manual') return null
  if (state.current === s.key) return 'reading'
  if (state.keys !== null && !state.keys.includes(s.key)) return null
  const read = s.last_run_at !== null && state.started_at !== null && s.last_run_at >= state.started_at
  return read ? null : 'waiting'
}
