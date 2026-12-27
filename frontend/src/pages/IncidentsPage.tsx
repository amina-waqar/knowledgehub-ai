import { useState } from 'react'

import { messageOf, type ApiClient } from '../api'
import GettingStarted from '../components/GettingStarted'
import IncidentCard from '../components/IncidentCard'
import { useApiData } from '../hooks/useApiData'
import type { Incident, IncidentListResponse } from '../types/Incident'
import IncidentDetail from './IncidentDetail'

type IncidentsPageProps = {
  client: ApiClient
  canEdit: boolean
  onGoToDocuments?: () => void
}

function IncidentsPage({ client, canEdit, onGoToDocuments }: IncidentsPageProps) {
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const list = useApiData<IncidentListResponse>(client, selectedId === null ? '/incidents' : null)

  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [severity, setSeverity] = useState('medium')
  const [startedAt, setStartedAt] = useState('')
  const [area, setArea] = useState('')
  const [isCreating, setIsCreating] = useState(false)
  const [createError, setCreateError] = useState('')

  async function createIncident() {
    if (!title.trim()) {
      setCreateError('Please enter an incident title.')
      return
    }

    setIsCreating(true)
    setCreateError('')

    try {
      const created = await client.request<Incident>('/incidents', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title: title.trim(),
          // The affected area, if given, is part of the description so it also guides the search.
          description: [description.trim(), area.trim() && `Affected area: ${area.trim()}`].filter(Boolean).join('\n'),
          severity,
          status: 'open',
          // The browser's own time zone; the server stores it as an exact moment.
          ...(startedAt ? { started_at: new Date(startedAt).toISOString() } : {}),
        }),
      })
      setTitle('')
      setDescription('')
      setSeverity('medium')
      setStartedAt('')
      setArea('')
      setSelectedId(created.id)
    } catch (error) {
      setCreateError(messageOf(error))
    } finally {
      setIsCreating(false)
    }
  }

  if (selectedId !== null) {
    return (
      <IncidentDetail
        key={selectedId}
        client={client}
        incidentId={selectedId}
        canEdit={canEdit}
        onBack={() => {
          setSelectedId(null)
          list.reload()
        }}
      />
    )
  }

  const incidents = (list.data ?? list.previous)?.incidents ?? []

  return (
    <div className="page">
      <header className="page-header">
        <h1>Incidents</h1>
        <p className="page-subtitle">
          Select an incident to investigate it against your runbooks and logs.
        </p>
      </header>

      {incidents.length === 0 && !list.isLoading && !list.error && (
        <GettingStarted
          canEdit={canEdit}
          onGoToDocuments={() => onGoToDocuments?.()}
          onStartIncident={() => document.getElementById('incident-title')?.focus()}
        />
      )}

      {!canEdit ? (
        <p className="workspace-note">You have view-only access to this workspace.</p>
      ) : (
        <form
          className="panel incident-form"
          onSubmit={(event) => {
            event.preventDefault()
            void createIncident()
          }}
        >
          <h2>New incident</h2>

          <div className="incident-form-row">
            <div className="field">
              <label htmlFor="incident-title">Title</label>
              <input
                id="incident-title"
                className="input"
                type="text"
                placeholder="e.g. Production API latency spike"
                value={title}
                onChange={(event) => setTitle(event.target.value)}
              />
            </div>

            <div className="field">
              <label htmlFor="incident-severity">Severity</label>
              <select
                id="incident-severity"
                className="select"
                value={severity}
                onChange={(event) => setSeverity(event.target.value)}
              >
                <option value="low">Low</option>
                <option value="medium">Medium</option>
                <option value="high">High</option>
                <option value="critical">Critical</option>
              </select>
            </div>
          </div>

          <div className="field">
            <label htmlFor="incident-description">Description</label>
            <textarea
              id="incident-description"
              className="textarea"
              rows={3}
              placeholder="Describe what people see, for example: customers cannot pay and the page keeps spinning."
              value={description}
              onChange={(event) => setDescription(event.target.value)}
            />
          </div>

          <details className="disclosure">
            <summary>More details (optional)</summary>
            <div className="disclosure-body">
              <div className="field">
                <label htmlFor="incident-area">Which part is affected? (optional)</label>
                <input
                  id="incident-area"
                  className="input"
                  type="text"
                  placeholder="e.g. checkout, login, reports, or a service name"
                  value={area}
                  onChange={(event) => setArea(event.target.value)}
                />
              </div>
              <div className="field">
                <label htmlFor="incident-started-at">When did it start? (optional)</label>
                <input
                  id="incident-started-at"
                  className="input"
                  type="datetime-local"
                  value={startedAt}
                  onChange={(event) => setStartedAt(event.target.value)}
                />
                <p className="section-note">
                  In your time zone. It narrows which logs are searched and improves the results.
                </p>
              </div>
            </div>
          </details>

          {createError && <p className="error-message">{createError}</p>}

          <div className="form-actions">
            <button type="submit" className="btn btn-primary" disabled={isCreating || !title.trim()}>
              {isCreating ? 'Creating...' : 'Create Incident'}
            </button>
          </div>
        </form>
      )}

      <section className="section" aria-label="Incident list">
        {list.error ? (
          <p className="error-message">
            {list.error}{' '}
            <button type="button" className="btn btn-sm" onClick={list.reload}>
              Try again
            </button>
          </p>
        ) : list.isLoading && incidents.length === 0 ? (
          <p className="state" role="status">
            Loading incidents...
          </p>
        ) : incidents.length === 0 ? (
          <p className="state">No incidents found.</p>
        ) : (
          <ul className="incident-list">
            {incidents.map((incident) => (
              <li key={incident.id}>
                <IncidentCard
                  title={incident.title}
                  description={incident.description}
                  severity={incident.severity}
                  status={incident.status}
                  onSelect={() => setSelectedId(incident.id)}
                />
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}

export default IncidentsPage
