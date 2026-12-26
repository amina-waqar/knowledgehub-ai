import { deferred, header, method, mockFetch, type MockReply } from './mockFetch'
import type { Workspace } from '../types/Workspace'

export const noEvidence = {
  incident_id: 1,
  investigation: {
    strength: 'none',
    window: { start: null, end: null, source: 'none', is_hypothesis: true },
    services_mentioned: [],
    services_in_evidence: [],
    earliest_sign: null,
    missing: [],
    note: 'Scores rank evidence against each other.',
  },
  log_evidence: [],
}

export const ACME: Workspace = { id: 1, name: 'Acme', role: 'owner' }
export const OTHER: Workspace = { id: 2, name: 'Other team', role: 'viewer' }

export const logDocument = {
  id: 7,
  title: 'Checkout log',
  type: 'log',
  status: 'processed',
  uploaded_at: '2026-12-01T10:00:00+00:00',
  chunk_count: null,
  entry_count: 120,
  original_filename: 'checkout.log',
  size_bytes: 4096,
}

export const summary = {
  document_id: 7,
  document: {
    id: 7,
    title: 'Checkout log',
    status: 'processed',
    uploaded_at: '2026-12-01T10:00:00+00:00',
    original_filename: 'checkout.log',
    size_bytes: 4096,
  },
  total_log_entries: 120,
  first_log_entry_at: '2026-12-01T09:00:00+00:00',
  last_log_entry_at: '2026-12-01T10:00:00+00:00',
  level_counts: { ERROR: 20, INFO: 100 },
  services: { checkout: 100, cart: 20 },
  unparsed_count: 3,
  top_message_clusters: [{ message: 'payment timeout', count: 9 }],
  ingest_stats: null,
}

export function entry(id: number, message: string, extra: object = {}) {
  return {
    id,
    line_number: id,
    timestamp: '2026-12-01T09:00:00+00:00',
    level: 'ERROR',
    original_level: 'ERROR',
    service: 'checkout',
    message,
    parse_status: 'parsed',
    attributes: null,
    ...extra,
  }
}

export function entries(rows: object[], nextOffset: number | null = null, total?: number) {
  return {
    document_id: 7,
    limit: 50,
    offset: 0,
    count: rows.length,
    next_offset: nextOffset,
    entries: rows,
    ...(total === undefined ? {} : { total }),
  }
}

type Routes = (
  url: string,
  init: RequestInit | undefined,
  workspaceId: string
) => MockReply | Promise<MockReply> | undefined

// A signed-in user with two workspaces; `routes` answers first.
export function signedInApi(routes: Routes, workspaces: () => Workspace[] = () => [ACME, OTHER]) {
  localStorage.setItem('token', 'tok')

  return mockFetch((url, init) => {
    const workspaceId = header(init, 'X-Workspace-Id') ?? ''
    const custom = routes(url, init, workspaceId)
    if (custom) return custom

    if (url === '/me') {
      return { body: { id: 1, username: 'alice', email: 'a@example.com', is_admin: false } }
    }
    if (url === '/workspaces') return { body: { workspaces: workspaces() } }
    if (url === '/incidents' && method(init) === 'GET') return { body: { count: 0, incidents: [] } }
    if (url === '/documents') {
      const mine = workspaceId === '1'
      return {
        body: {
          count: mine ? 1 : 0,
          documents: mine ? [logDocument] : [],
          can_manage: mine,
        },
      }
    }
    if (url === '/logs/7/summary') return { body: summary }
    if (url === '/logs/7/clusters') return { body: { document_id: 7, clusters: [], more: false } }
    if (/^\/incidents\/\d+\/evidence$/.test(url)) return { body: noEvidence }
    return undefined
  })
}

export { deferred }
