import { memo } from 'react'

import { formatOccurrences } from '../format'
import { LOG_LEVELS, type LogSummary } from '../types/Log'

function Metric({ label, value, tone }: { label: string; value: number; tone?: 'danger' | 'warning' }) {
  return (
    <div className="metric">
      <p className="metric-label">{label}</p>
      <p className={tone ? `metric-value is-${tone}` : 'metric-value'}>{value.toLocaleString()}</p>
    </div>
  )
}

function LogSummaryPanel({ summary }: { summary: LogSummary }) {
  const stats = summary.ingest_stats
  const levels = summary.level_counts
  const present = LOG_LEVELS.filter((level) => levels[level])

  return (
    <>
      <section className="section" aria-label="File summary">
        <div className="metrics">
          <Metric label="Total entries" value={summary.total_log_entries} />
          <Metric label="Errors" value={levels.ERROR ?? 0} tone={levels.ERROR ? 'danger' : undefined} />
          {levels.FATAL ? <Metric label="Fatal" value={levels.FATAL} tone="danger" /> : null}
          <Metric label="Warnings" value={levels.WARN ?? 0} tone={levels.WARN ? 'warning' : undefined} />
          <Metric label="Unparsed" value={summary.unparsed_count} />
        </div>

        <ul className="level-breakdown" aria-label="Entries by severity">
          <li>By severity:</li>
          {present.map((level) => (
            <li key={level}>
              <span className={`level level-${level.toLowerCase()}`}>{level}</span>
              {levels[level].toLocaleString()}
            </li>
          ))}
        </ul>
      </section>

      {stats ? (
        <details className="disclosure">
          <summary>Ingestion details</summary>
          <div className="disclosure-body">
            <dl className="kv">
              <dt>File format</dt>
              <dd>{stats.format}</dd>
              <dt>Lines read</dt>
              <dd>{stats.physical_lines}</dd>
              <dt>Blank lines</dt>
              <dd>{stats.blank_lines}</dd>
              <dt>Oversized lines</dt>
              <dd>{stats.oversized_lines}</dd>
              <dt>Continuation lines merged</dt>
              <dd>{stats.merged_lines}</dd>
              <dt>Secrets masked</dt>
              <dd>{stats.redactions_total}</dd>
              <dt>Parsing status</dt>
              <dd>
                {Object.entries(stats.parse_status)
                  .map(([name, count]) => `${name}: ${count}`)
                  .join(', ')}
              </dd>
            </dl>
          </div>
        </details>
      ) : (
        <p className="workspace-note">
          No ingestion details: this file was stored before they were recorded.
        </p>
      )}

      {summary.top_message_clusters.length > 0 && (
        <details className="disclosure">
          <summary>Most frequent messages</summary>
          <div className="disclosure-body">
            <p className="section-note">
              Identical messages, counted exactly. Similar messages are not grouped.
            </p>
            <ol className="frequent">
              {summary.top_message_clusters.map((cluster) => (
                <li key={cluster.message}>
                  <pre className="log-text">{cluster.message}</pre>
                  <span className="count">{formatOccurrences(cluster.count)}</span>
                </li>
              ))}
            </ol>
          </div>
        </details>
      )}
    </>
  )
}

export default memo(LogSummaryPanel)
