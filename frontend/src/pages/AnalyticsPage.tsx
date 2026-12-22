import type { ApiClient } from '../api'
import Timestamp from '../components/Timestamp'
import { useApiData } from '../hooks/useApiData'
import type { AnalyticsSummary } from '../types/Analytics'

function Metric({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="metric">
      <p className="metric-label">{label}</p>
      <p className="metric-value">{value}</p>
    </div>
  )
}

function AnalyticsPage({ client }: { client: ApiClient }) {
  const { data: analytics, error, isLoading, reload } = useApiData<AnalyticsSummary>(
    client,
    '/analytics/summary'
  )

  return (
    <div className="page">
      <header className="page-header">
        <h1>Analytics</h1>
        <p className="page-subtitle">Questions asked, feedback received and what the workspace holds.</p>
      </header>

      {isLoading ? (
        <p className="state" role="status">
          Loading analytics...
        </p>
      ) : error ? (
        <p className="error-message">
          {error}{' '}
          <button type="button" className="btn btn-sm" onClick={reload}>
            Try again
          </button>
        </p>
      ) : analytics ? (
        <>
          <section className="section" aria-label="Usage">
            <h2>Usage</h2>
            <div className="metrics">
              <Metric label="Total questions" value={analytics.total_questions} />
              <Metric label="Log entries" value={analytics.total_log_entries} />
            </div>
          </section>

          <section className="section" aria-label="Feedback">
            <h2>Feedback</h2>
            <div className="metrics">
              <Metric label="Feedback responses" value={analytics.total_feedback} />
              <Metric label="Helpful rate" value={`${(analytics.helpful_rate * 100).toFixed(1)}%`} />
              <Metric label="Helpful" value={analytics.helpful_count} />
              <Metric label="Unhelpful" value={analytics.unhelpful_count} />
            </div>
          </section>

          <section className="section" aria-label="Knowledge base">
            <h2>Knowledge base</h2>
            <div className="metrics">
              <Metric label="Runbooks" value={analytics.documents.runbooks} />
              <Metric label="Logs" value={analytics.documents.logs} />
              <Metric label="Chunks" value={analytics.total_chunks} />
            </div>
          </section>

          <section className="section" aria-label="Recent questions">
            <h2>Recent questions</h2>
            {analytics.recent_questions.length === 0 ? (
              <p className="state">No recent questions found.</p>
            ) : (
              <ul className="recent-list">
                {analytics.recent_questions.map((item) => (
                  <li key={item.id} className="recent-question">
                    <p className="question">{item.question}</p>
                    <p className="meta">
                      Incident {item.incident_id} · answered <Timestamp value={item.answered_at} />
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </>
      ) : (
        <p className="state">No analytics available.</p>
      )}
    </div>
  )
}

export default AnalyticsPage
