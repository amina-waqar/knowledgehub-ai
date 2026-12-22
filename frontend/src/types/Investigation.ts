export type Citation = {
  source_number: number
  document_id: number
  document_title: string
  chunk_id: number
  chunk_order: number
  similarity: number
  truncated?: boolean
  withheld?: boolean
}

export type LogPattern = {
  reference: string
  message: string
  level: string
  occurrence_count: number
  document_id: number
  document_title: string
  latest_timestamp: string | null
  line_number: number | null
  truncated?: boolean
  withheld?: boolean
}

export type SafetyReport = {
  status: 'passed' | 'warning' | 'command_removed' | 'blocked'
  destructive_commands: { origin: string; source_number: number | null }[]
  withheld_evidence: string[]
}

export type InvestigationResponse = {
  incident_id: number
  question_log_id: number
  question: string
  answer: string
  safety?: SafetyReport
  citations: Citation[]
  grounded: boolean

  llm: {
    provider: string
    model: string
    degraded: boolean
    error: string | null
  }

  retrieval: {
    backend: string
    threshold: number
    chunks_used: number
    historical_log_patterns_used: number
  }

  historical_log_patterns: LogPattern[]
  message: string
}
