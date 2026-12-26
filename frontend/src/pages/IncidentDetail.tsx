import { useEffect, useRef, useState } from 'react'

import { messageOf, type ApiClient } from '../api'
import AiAnswer from '../components/AiAnswer'
import Breadcrumb from '../components/Breadcrumb'
import Timestamp from '../components/Timestamp'
import WhatWeFound from '../components/WhatWeFound'
import { capitalise, severityTone } from '../format'
import { useApiData } from '../hooks/useApiData'
import { useElapsedSeconds } from '../hooks/useElapsedSeconds'
import type { Incident } from '../types/Incident'
import type { InvestigationResponse } from '../types/Investigation'
import LogExplorer from './LogExplorer'

type IncidentDetailProps = {
  client: ApiClient
  incidentId: number
  canEdit: boolean
  onBack: () => void
}

function ModelWait({ onCancel }: { onCancel: () => void }) {
  const seconds = useElapsedSeconds()

  return (
    <div className="waiting" role="status">
      <span className="spinner" aria-hidden="true" />
      <p>
        Retrieving evidence and waiting for the model ({seconds}s). A local model can take a minute
        or more. The answer appears once it has passed the safety checks.
      </p>
      <button type="button" className="btn btn-sm" onClick={onCancel}>
        Stop waiting
      </button>
    </div>
  )
}

function IncidentDetail({ client, incidentId, canEdit, onBack }: IncidentDetailProps) {
  const incident = useApiData<Incident>(client, `/incidents/${incidentId}`)

  const [question, setQuestion] = useState('')
  const [isAsking, setIsAsking] = useState(false)
  const [askError, setAskError] = useState('')
  const [result, setResult] = useState<InvestigationResponse | null>(null)

  const [isSubmittingFeedback, setIsSubmittingFeedback] = useState(false)
  const [feedback, setFeedback] = useState<boolean | null>(null)
  const [feedbackError, setFeedbackError] = useState('')

  const request = useRef<AbortController | null>(null)

  // A log opened from the evidence. The investigation stays mounted behind it,
  // so the answer is still there on return.
  const [openLog, setOpenLog] = useState<{ id: number; title: string } | null>(null)

  // Leaving the incident (or the workspace) drops the question in flight.
  useEffect(() => () => request.current?.abort(), [])

  async function ask(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()

    if (isAsking || !question.trim()) {
      return
    }

    const controller = new AbortController()
    request.current = controller
    setIsAsking(true)
    setAskError('')
    setResult(null)
    setFeedback(null)
    setFeedbackError('')

    const form = new FormData()
    form.append('question', question)

    try {
      const answer = await client.request<InvestigationResponse>(
        `/incidents/${incidentId}/ask?top_k_chunks=5`,
        { method: 'POST', body: form, signal: controller.signal }
      )
      if (!controller.signal.aborted) {
        setResult(answer)
        setIsAsking(false)
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        setAskError(messageOf(error))
        setIsAsking(false)
      }
    }
  }

  function stopWaiting() {
    request.current?.abort()
    setIsAsking(false)
    setAskError(
      'Stopped waiting. The server may still finish and save this question; no answer is shown here.'
    )
  }

  async function submitFeedback(isHelpful: boolean) {
    if (!result) {
      return
    }

    setIsSubmittingFeedback(true)
    setFeedbackError('')

    try {
      await client.request('/feedback', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          question_log_id: result.question_log_id,
          is_helpful: isHelpful,
          feedback_text: '',
        }),
      })
      setFeedback(isHelpful)
    } catch (error) {
      setFeedbackError(messageOf(error))
    } finally {
      setIsSubmittingFeedback(false)
    }
  }

  const data = incident.data

  if (!data) {
    return incident.error ? (
      <div className="page">
        <Breadcrumb trail={[{ label: 'Incidents', onSelect: onBack }, { label: 'Incident' }]} />
        <p className="error-message">{incident.error}</p>
      </div>
    ) : (
      <p className="state" role="status">
        Loading incident...
      </p>
    )
  }

  return (
    <>
      {openLog && (
        <LogExplorer
          key={openLog.id}
          client={client}
          documentId={openLog.id}
          trail={[
            { label: 'Incidents', onSelect: onBack },
            { label: data.title, title: 'Back to investigation', onSelect: () => setOpenLog(null) },
          ]}
          fallbackTitle={openLog.title}
        />
      )}

      {/* Hidden, not unmounted, while a log is open: the question and answer survive. */}
      <div className="page page-centered" hidden={openLog !== null}>
        <header className="page-header">
          <Breadcrumb trail={[{ label: 'Incidents', onSelect: onBack }, { label: data.title }]} />
          <h1>{data.title}</h1>

          <div className="page-meta">
            {data.severity && (
              <span>
                <span className={`badge ${severityTone(data.severity)}`}>
                  Severity: {capitalise(data.severity)}
                </span>
              </span>
            )}
            <span>
              <span className="badge">Status: {capitalise(data.status)}</span>
            </span>
            <span>
              Created <Timestamp value={data.created_at} />
            </span>
            {data.started_at && (
              <span>
                Started <Timestamp value={data.started_at} />
              </span>
            )}
          </div>

          {data.description && <p className="prose">{data.description}</p>}
        </header>

        <WhatWeFound
          key={incidentId}
          folded={result !== null || isAsking}
          client={client}
          incidentId={incidentId}
          onOpenLog={(id, title) => setOpenLog({ id, title })}
        />

        <section className="investigation" aria-label="AI investigation">
          <h2>AI Investigation</h2>

          {!canEdit ? (
            <p className="workspace-note">Viewers can read incidents but cannot ask questions.</p>
          ) : (
            <form className="investigation-form" onSubmit={ask}>
              <label htmlFor="incident-question" className="field-label">
                Ask a question about this incident
              </label>

              <textarea
                id="incident-question"
                className="textarea"
                value={question}
                maxLength={2000}
                onChange={(event) => setQuestion(event.target.value)}
                placeholder="Example: What is the likely cause of this timeout?"
                rows={4}
              />

              <div className="form-actions">
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={isAsking || !question.trim()}
                >
                  {isAsking ? 'Investigating...' : 'Ask AI'}
                </button>
              </div>
            </form>
          )}

          {isAsking && <ModelWait onCancel={stopWaiting} />}

          {askError && <p className="error-message">{askError}</p>}

          {result && (
            <AiAnswer result={result} onOpenLog={(id, title) => setOpenLog({ id, title })} />
          )}

          {result && !result.llm.degraded && (
            <div className="feedback" role="group" aria-label="Feedback">
              <p>Was this answer helpful?</p>

              <div className="feedback-buttons">
                {[true, false].map((value) => (
                  <button
                    key={String(value)}
                    type="button"
                    className={feedback === value ? 'btn btn-sm feedback-button selected' : 'btn btn-sm feedback-button'}
                    aria-pressed={feedback === value}
                    disabled={isSubmittingFeedback}
                    onClick={() => submitFeedback(value)}
                  >
                    {value ? 'Helpful' : 'Not Helpful'}
                  </button>
                ))}
              </div>

              {feedback !== null && (
                <p className="success-message" role="status">
                  {feedback ? 'Thanks for the feedback!' : 'Thanks — your feedback was recorded.'}
                </p>
              )}

              {feedbackError && <p className="error-message">{feedbackError}</p>}
            </div>
          )}
        </section>
      </div>
    </>
  )
}

export default IncidentDetail
