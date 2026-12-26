export const PAGE_SIZE = 50

export type LogFilters = {
  q: string
  levels: string[]
  service: string
  // One recurring message, as named by the clusters list.
  template: string
  start: string
  end: string
  includeUnparsed: boolean
  includeRaw: boolean
}

export const NO_FILTERS: LogFilters = {
  q: '',
  levels: [],
  service: '',
  template: '',
  start: '',
  end: '',
  includeUnparsed: true,
  includeRaw: false,
}

// The server reads a time without a zone as UTC, which is what the inputs ask for.
export function entriesPath(documentId: number, filters: LogFilters, offset: number): string {
  const params = new URLSearchParams()
  for (const level of filters.levels) {
    params.append('level', level)
  }
  if (filters.service) params.set('service', filters.service)
  if (filters.q) params.set('q', filters.q)
  if (filters.template) params.set('template', filters.template)
  if (filters.start) params.set('start', filters.start)
  // The input stops at minutes and the server's end is inclusive: take the whole minute.
  if (filters.end) {
    params.set('end', filters.end.length === 16 ? `${filters.end}:59.999999` : filters.end)
  }
  if (!filters.includeUnparsed) params.set('include_unparsed', 'false')
  if (filters.includeRaw) params.set('include_raw', 'true')
  // Counting matches costs a query, so it is asked for on the first page only.
  if (offset === 0) params.set('include_total', 'true')
  params.set('limit', String(PAGE_SIZE))
  params.set('offset', String(offset))
  return `/logs/${documentId}/entries?${params}`
}
