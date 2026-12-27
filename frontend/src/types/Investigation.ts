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
  investigation?: InvestigationSummary
  grounding?: {
    used: 'model' | 'deterministic_fallback'
    fallback_reason?: string
    claims: number
    citations: number
    invalid_citations: string[]
    uncited_factual_count: number
    weakly_supported_count: number
    supported_share: number | null
    support_method: string
  }
  // Documentation and log evidence are separate questions.
  evidence_status?: {
    runbooks: { available: boolean; excerpts_used: number }
    logs: { strength: 'strong' | 'partial' | 'none'; records_used: number }
  }
  message: string
}

// Added by the investigation engine. Every field is optional because an
// answer saved by an older server does not have them.
export type EvidenceRepresentative = {
  entry_id: number
  timestamp: string | null
  service: string | null
  document_id: number
  line_number: number | null
  message: string
  withheld?: boolean
}

export type EvidenceItem = LogPattern & {
  entry_id: number
  reasons?: string[]
  window_occurrences?: number
  first_timestamp?: string | null
  services?: string[]
  analysed?: boolean
  related_via?: string[]
  symptom_terms?: string[]
  representatives?: EvidenceRepresentative[]
  condition?: 'failure' | 'degradation' | 'advisory' | 'change' | 'normal'
  category?: string | null
  outside_window_occurrences?: number
  // How this item was tied to the leading evidence: observed (shared id) or inferred (reasoned).
  relationship?: { kind: 'observed' | 'inferred' | 'co-occurring'; basis: string } | null
}

export type Assessment = {
  observations: string[]
  explanations: {
    explanation: string
    supported_by: number[]
    check: string
    rival: boolean
    support?: number
    services?: string[]
    conflicts?: string[]
  }[]
  competing: boolean
  conflicts: string[]
  next_steps: string[]
}

export type InvestigationSummary = {
  assessment?: Assessment
  strength: 'strong' | 'partial' | 'none'
  window: { start: string | null; end: string | null; source: string; is_hypothesis: boolean }
  services_mentioned: string[]
  services_in_evidence: { service: string; entries: number }[]
  earliest_sign: string | null
  missing: string[]
  scanned?: { groups: number; truncated: boolean }
  timeline?: {
    reported_start: string | null
    search_window: { start: string | null; end: string | null; source: string; is_hypothesis: boolean }
    earliest_relevant_event: string | null
    inferred_onset: string | null
    history_outside_window: number
    note: string
  }
  notices?: { kind: string; message: string; occurrences: number; document_id: number | null; document_title: string | null; line_number: number | null; note: string }[]
  follow_up_questions?: { id: string; question: string; why: string }[]
  note: string
}

export type EvidenceResponse = {
  incident_id: number
  investigation: InvestigationSummary
  log_evidence: EvidenceItem[]
}
