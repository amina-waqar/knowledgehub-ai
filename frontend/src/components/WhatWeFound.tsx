import { type ApiClient } from '../api'
import { formatOccurrences, formatUtc } from '../format'
import { useApiData } from '../hooks/useApiData'
import type { EvidenceItem, EvidenceResponse } from '../types/Investigation'

type WhatWeFoundProps = {
  client: ApiClient
  incidentId: number
  onOpenLog: (documentId: number, title: string) => void
  // Once an answer is on the page the same evidence is listed with the answer's
  // citations, so this summary folds away instead of repeating it.
  folded?: boolean
}

const SHOWN_AT_FIRST = 3

const RELATIONSHIP_LABEL: Record<string, string> = {
  observed: 'Observed link (shared identifier)',
  inferred: 'Inferred link (reasoned from the messages, not proven)',
  'co-occurring': 'Happened at the same time (this alone does not show they are related)',
}

function describeStrength(strength: EvidenceResponse['investigation']['strength']): string {
  if (strength === 'strong') {
    return 'Strong match: these log messages closely fit the incident description.'
  }
  if (strength === 'partial') {
    return 'Partial match: treat these as leads to check, not as findings.'
  }
  return 'No log messages matched this incident well enough to show.'
}

function EvidenceRow({
  item,
  number,
  onOpenLog,
}: {
  item: EvidenceItem
  number: number
  onOpenLog: WhatWeFoundProps['onOpenLog']
}) {
  const inWindow = item.window_occurrences ?? 0
  // Never render an empty bullet, and never an empty "why" section.
  const reasons = (item.reasons ?? []).map((reason) => reason.trim()).filter(Boolean)

  return (
    <li className="evidence-item">
      <p className="evidence-title">
        <span className="evidence-ref">[{number}]</span>
        <span className={`level level-${item.level.toLowerCase()}`}>{item.level}</span>
        <span>{item.document_title}</span>
      </p>
      <pre className="log-text">{item.message}</pre>
      {item.truncated && <p className="evidence-meta">This message is longer than shown; open the log file to read all of it.</p>}
      <p className="evidence-meta">
        Seen {formatOccurrences(item.occurrence_count)}
        {inWindow > 0 && ` · ${inWindow.toLocaleString()} in the suspected period`}
        {item.services && item.services.length > 0 && ` · ${item.services.join(', ')}`}
        {item.analysed === false && ' · counted by exact message'}
      </p>
      {item.relationship && (
        <p className="evidence-meta">
          {RELATIONSHIP_LABEL[item.relationship.kind] ?? 'Related'}: {item.relationship.basis}
        </p>
      )}
      {reasons.length > 0 && (
        <details className="disclosure">
          <summary>Why this was chosen</summary>
          <div className="disclosure-body">
            <ul className="plain-list">
              {reasons.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          </div>
        </details>
      )}
      <button
        type="button"
        className="btn btn-sm"
        onClick={() => onOpenLog(item.document_id, item.document_title)}
      >
        Open log file
      </button>
    </li>
  )
}

function WhatWeFound({ client, incidentId, onOpenLog, folded = false }: WhatWeFoundProps) {
  const evidence = useApiData<EvidenceResponse>(client, `/incidents/${incidentId}/evidence`)
  const data = evidence.data

  const body = evidence.error ? (
        <p className="error-message">
          Could not search the logs: {evidence.error}{' '}
          <button type="button" className="btn btn-sm" onClick={evidence.reload}>
            Try again
          </button>
        </p>
      ) : !data ? (
        <p className="state" role="status">
          Searching your logs...
        </p>
      ) : (
        <FoundBody data={data} onOpenLog={onOpenLog} />
      )

  return (
    <section className="investigation" aria-label="What we found in your logs">
      {folded ? (
        <details className="disclosure" key="folded">
          <summary>What we found in your logs (before the question)</summary>
          <div className="disclosure-body">{body}</div>
        </details>
      ) : (
        <>
          <h2>What we found in your logs</h2>
          {body}
        </>
      )}
    </section>
  )
}

export function FoundBody({ data, onOpenLog }: { data: EvidenceResponse; onOpenLog: WhatWeFoundProps['onOpenLog'] }) {
  const summary = data.investigation
  const items = data.log_evidence
  // Older or empty responses may lack the parts; treat them as no assessment.
  const assessment = summary.assessment?.observations ? summary.assessment : undefined
  const started = summary.earliest_sign
    ? `${formatUtc(summary.earliest_sign)} (earliest sign in these logs)`
    : summary.window.start
      ? `Around ${formatUtc(summary.window.start)} to ${formatUtc(summary.window.end)} (period searched, from the start time given)`
      : 'Not known'

  return (
    <>
      <p className={summary.strength === 'none' ? 'notice' : 'prose'}>
        <strong>{describeStrength(summary.strength)}</strong>
      </p>

      {summary.notices && summary.notices.length > 0 && (
        <div className="notice" role="note">
          <strong>Security notice.</strong> {summary.notices.reduce((n, notice) => n + notice.occurrences, 0).toLocaleString()} log
          line(s) contain text addressed to an AI assistant
          {summary.notices[0].document_title ? ` (for example in ${summary.notices[0].document_title}` : ''}
          {summary.notices[0].line_number ? `, line ${summary.notices[0].line_number}` : ''}
          {summary.notices[0].document_title ? ')' : ''}. They were not used as evidence and were not sent to the AI. Check
          where they came from.
        </div>
      )}

      {items.length > 0 && assessment && (
        <>
          <h3>What the logs show</h3>
          <ul className="plain-list">
            {assessment.observations.map((text) => (
              <li key={text}>{text}</li>
            ))}
          </ul>
          <dl className="kv">
            <dt>Started</dt>
            <dd>{started}</dd>
            {summary.timeline && (
              <>
                <dt>You reported</dt>
                <dd>{summary.timeline.reported_start ? formatUtc(summary.timeline.reported_start) : 'No start time given'}</dd>
                <dt>Earliest related event in the logs</dt>
                <dd>
                  {summary.timeline.earliest_relevant_event
                    ? formatUtc(summary.timeline.earliest_relevant_event)
                    : 'None found'}
                </dd>
                <dt>Likely onset</dt>
                <dd>
                  {summary.timeline.inferred_onset
                    ? `${formatUtc(summary.timeline.inferred_onset)} (inferred from the logs)`
                    : 'Cannot be inferred'}
                </dd>
                {summary.timeline.history_outside_window > 0 && (
                  <>
                    <dt>Earlier history</dt>
                    <dd>
                      {summary.timeline.history_outside_window.toLocaleString()} matching entries occurred outside the
                      searched period
                    </dd>
                  </>
                )}
              </>
            )}
            <dt>Services in the evidence</dt>
            <dd>
              {summary.services_in_evidence.length > 0
                ? summary.services_in_evidence.map((entry) => entry.service).join(', ')
                : 'Not known'}
            </dd>
          </dl>
        </>
      )}

      {assessment && assessment.explanations.length > 0 && (
        <>
          <h3>Possible explanations</h3>
          <p className="section-note">
            Ideas to check, not conclusions. The same messages can have other causes.
            {assessment.competing && ' More than one of these fits the evidence about equally well.'}
          </p>
          <ul className="plain-list">
            {assessment.explanations.map((entry) => (
              <li key={entry.explanation}>
                {entry.explanation} <span className="section-note">(evidence {entry.supported_by.map((n) => `[${n}]`).join(' ')})</span>
                {entry.conflicts && entry.conflicts.length > 0 && (
                  <ul className="plain-list">
                    {entry.conflicts.map((text) => (
                      <li key={text}>Against this: {text}</li>
                    ))}
                  </ul>
                )}
              </li>
            ))}
          </ul>
        </>
      )}

      {assessment && assessment.conflicts.length > 0 && (
        <>
          <h3>Evidence that does not fit together</h3>
          <ul className="plain-list">
            {assessment.conflicts.map((text) => (
              <li key={text}>{text}</li>
            ))}
          </ul>
        </>
      )}

      {items.length > 0 && (
        <>
          <h3>Supporting evidence</h3>
          <ol className="evidence-list" aria-label="Log evidence">
            {items.slice(0, SHOWN_AT_FIRST).map((item, index) => (
              <EvidenceRow key={`${item.entry_id}`} item={item} number={index + 1} onOpenLog={onOpenLog} />
            ))}
          </ol>

          {items.length > SHOWN_AT_FIRST && (
            <details className="disclosure">
              <summary>Show {items.length - SHOWN_AT_FIRST} more</summary>
              <div className="disclosure-body">
                <ol className="evidence-list" start={SHOWN_AT_FIRST + 1}>
                  {items.slice(SHOWN_AT_FIRST).map((item, index) => (
                    <EvidenceRow key={`${item.entry_id}`} item={item} number={SHOWN_AT_FIRST + index + 1} onOpenLog={onOpenLog} />
                  ))}
                </ol>
              </div>
            </details>
          )}
        </>
      )}

      {assessment && assessment.next_steps.length > 0 && (
        <>
          <h3>What to check next</h3>
          <ul className="plain-list">
            {assessment.next_steps.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ul>
        </>
      )}

      {summary.follow_up_questions && summary.follow_up_questions.length > 0 && (
        <>
          <h3>Questions that would sharpen this</h3>
          <p className="section-note">Optional. Add the answers to the incident description and look again.</p>
          <ul className="plain-list">
            {summary.follow_up_questions.map((entry) => (
              <li key={entry.question}>
                {entry.question} <span className="section-note">({entry.why})</span>
              </li>
            ))}
          </ul>
        </>
      )}

      {summary.missing.length > 0 && (
        <>
          <h3>What is still unknown</h3>
          <ul className="plain-list">
            {summary.missing.map((text) => (
              <li key={text}>{text}</li>
            ))}
          </ul>
        </>
      )}

      <p className="ai-disclaimer">{summary.note}</p>
    </>
  )
}

export default WhatWeFound
