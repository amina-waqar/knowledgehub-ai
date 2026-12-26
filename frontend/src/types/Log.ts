export const LOG_LEVELS = ['FATAL', 'ERROR', 'WARN', 'INFO', 'DEBUG', 'UNKNOWN'] as const

export type LogEntry = {
  id: number
  line_number: number
  timestamp: string | null
  level: string
  original_level: string | null
  service: string | null
  message: string
  parse_status: string
  attributes: Record<string, unknown> | null
  raw?: string | null
}

export type LogCluster = {
  template: string | null
  analysed: boolean
  level: string
  count: number
  first_at: string | null
  last_at: string | null
  example_entry_id: number
  example_message: string
  // The message with ids, numbers and times replaced by placeholders: what the group is.
  pattern?: string
  condition?: 'failure' | 'degradation' | 'advisory' | 'change' | 'normal'
  recurring?: boolean
  service?: string | null
  // "recorded" comes from the file; "inferred" is our guess from the shape of the line.
  service_source?: 'recorded' | 'inferred' | null
}

export type LogClustersResponse = {
  document_id: number
  clusters: LogCluster[]
  more: boolean
  omitted?: number
  scope?: 'problems' | 'all'
}

export type LogEntriesResponse = {
  document_id: number
  limit: number
  offset: number
  count: number
  next_offset: number | null
  entries: LogEntry[]
  total?: number
}

export type IngestStats = {
  format: string
  records: number
  physical_lines: number
  blank_lines: number
  merged_lines: number
  overflow_records: number
  oversized_lines: number
  levels: Record<string, number>
  parse_status: Record<string, number>
  flags: Record<string, number>
  redactions: Record<string, number>
  redactions_total: number
}

// The file's own details, sent with its summary.
export type LogDocument = {
  id: number
  title: string
  status: string
  uploaded_at: string | null
  original_filename: string | null
  size_bytes: number | null
}

export type LogSummary = {
  document_id: number
  document: LogDocument
  total_log_entries: number
  first_log_entry_at: string | null
  last_log_entry_at: string | null
  level_counts: Record<string, number>
  services: Record<string, number>
  unparsed_count: number
  top_message_clusters: { message: string; count: number }[]
  ingest_stats: IngestStats | null
}

export type UploadResult = {
  id: number
  title: string
  type: string
  status: string
  log_entries_created?: number
  chunk_count?: number
  ingest_stats?: IngestStats
}
