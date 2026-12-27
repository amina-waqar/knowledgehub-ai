import { useState } from 'react'

import type { ApiClient } from '../api'
import { formatOccurrences, formatUtc } from '../format'
import { useApiData } from '../hooks/useApiData'
import type { LogClustersResponse } from '../types/Log'

type RecurringProblemsProps = {
  client: ApiClient
  documentId: number
  activeTemplate: string
  onSelect: (template: string, pattern: string) => void
}

const KIND: Record<string, string> = {
  failure: 'Failure',
  degradation: 'Slowdown or warning',
  change: 'Change',
  advisory: 'Notice',
  normal: 'Routine activity',
}

// Failures and slowdowns that happened more than once. Routine activity and one-off events are
// left out unless asked for, so a busy successful endpoint cannot crowd out a real problem.
function RecurringProblems({ client, documentId, activeTemplate, onSelect }: RecurringProblemsProps) {
  const [showAll, setShowAll] = useState(false)
  const clusters = useApiData<LogClustersResponse>(
    client,
    `/logs/${documentId}/clusters${showAll ? '?scope=all' : ''}`
  )
  const data = clusters.data
  const omitted = data?.omitted ?? 0

  return (
    <details className="disclosure">
      <summary>Recurring problems</summary>
      <div className="disclosure-body">
        {clusters.error ? (
          <p className="error-message">
            {clusters.error}{' '}
            <button type="button" className="btn btn-sm" onClick={clusters.reload}>
              Try again
            </button>
          </p>
        ) : !data ? (
          <p className="state" role="status">
            Grouping messages...
          </p>
        ) : data.clusters.length === 0 ? (
          <p className="state">
            {showAll ? 'No messages to group.' : 'No failure or slowdown in this file happened more than once.'}
          </p>
        ) : (
          <p className="section-note">
            {showAll
              ? 'Every message group, failures first. Messages that differ only in numbers, ids or times are counted together.'
              : 'Failures and slowdowns that happened more than once, failures first. Messages that differ only in numbers, ids or times are counted together.'}
          </p>
        )}

        {data && data.clusters.length > 0 && (
          <ol className="frequent">
            {data.clusters.map((cluster) => {
              const shownText = cluster.pattern ?? cluster.example_message
              const active = activeTemplate !== '' && activeTemplate === cluster.template
              return (
                <li key={`${cluster.template ?? cluster.example_entry_id}-${cluster.level}`}>
                  <pre className="log-text">{shownText}</pre>
                  <span className="frequent-meta">
                    {cluster.condition ? `${KIND[cluster.condition] ?? cluster.condition} · ` : ''}
                    {formatOccurrences(cluster.count)} · {cluster.level}
                    {cluster.recurring === false && ' · happened once'}
                    {cluster.service &&
                      ` · ${cluster.service}${cluster.service_source === 'inferred' ? ' (inferred from the line, not recorded)' : ''}`}
                    {cluster.first_at && ` · ${formatUtc(cluster.first_at)} to ${formatUtc(cluster.last_at)}`}
                    {!cluster.analysed && ' · exact message (stored before grouping)'}
                  </span>
                  {cluster.template && (
                    <button
                      type="button"
                      className="btn btn-sm"
                      aria-pressed={active}
                      onClick={() => onSelect(active ? '' : cluster.template!, shownText)}
                    >
                      {active ? 'Show all entries' : 'Show these entries'}
                    </button>
                  )}
                </li>
              )
            })}
          </ol>
        )}

        {data && (omitted > 0 || showAll) && (
          <p>
            <button type="button" className="btn btn-sm btn-wrap" aria-pressed={showAll} onClick={() => setShowAll((v) => !v)}>
              {showAll ? 'Only show recurring problems' : `Also show ${omitted} routine or one-off message groups`}
            </button>
          </p>
        )}
      </div>
    </details>
  )
}

export default RecurringProblems
