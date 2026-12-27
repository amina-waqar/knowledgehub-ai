import { formatOccurrences, formatUtc } from '../format'
import type { InvestigationResponse } from '../types/Investigation'
import FormattedAnswer from './FormattedAnswer'

type AiAnswerProps = {
  result: InvestigationResponse
  onOpenLog: (documentId: number, title: string) => void
}

// The numbers the answer cites, such as [1]. They are the model's claim.
function citedNumbers(answer: string): number[] {
  return [...new Set([...answer.matchAll(/\[(\d{1,2})\]/g)].map((match) => Number(match[1])))]
}

function SafetyNotices({ result }: { result: InvestigationResponse }) {
  const safety = result.safety
  if (!safety) {
    return null
  }

  const withheld = safety.withheld_evidence.map((reference) =>
    reference === 'incident'
      ? 'the incident description'
      : reference.startsWith('L')
        ? `log pattern ${reference}`
        : `runbook source [${reference}]`
  )

  return (
    <>
      {safety.status === 'blocked' && (
        <p className="notice notice-danger" role="alert">
          <strong>Answer withheld by the safety check.</strong> The model proposed a destructive
          action found nowhere in your evidence. Review the sources below yourself.
        </p>
      )}
      {safety.status === 'command_removed' && (
        <p className="notice notice-danger" role="alert">
          <strong>A destructive command was removed from this answer.</strong> It was not in any
          runbook. Do not run commands copied from logs.
        </p>
      )}
      {safety.status === 'warning' && (
        <p className="notice" role="alert">
          <strong>This answer contains a destructive command from a runbook.</strong> Confirm it
          applies and that a backup exists. LogLens never runs commands.
        </p>
      )}
      {withheld.length > 0 && (
        <p className="notice" role="alert">
          <strong>Possible planted instructions:</strong> text addressed to an AI in{' '}
          {withheld.join(', ')} was not sent to the model. Check the source.
        </p>
      )}
    </>
  )
}

// Everything here comes from the model or from uploaded files, so it is only
// ever rendered as text.
function AiAnswer({ result, onOpenLog }: AiAnswerProps) {
  const unavailable = result.llm.degraded
  const blocked = result.safety?.status === 'blocked'
  const patterns = result.historical_log_patterns
  const cited = citedNumbers(result.answer)
  const unknown = unavailable
    ? []
    : cited.filter((number) => !result.citations.some((c) => c.source_number === number))

  // What to say about a source depends on whether there is an answer to cite it.
  function citationStatus(number: number): string {
    if (unavailable) {
      return 'No answer was generated'
    }
    if (blocked) {
      return 'Answer withheld'
    }
    return cited.includes(number) ? 'Cited by the answer (unverified)' : 'Not cited by the answer'
  }

  return (
    <>
      {unavailable ? (
        <div className="notice notice-danger" role="alert">
          <p>
            <strong>The model is unavailable, so there is no AI analysis.</strong>
          </p>
          <p>
            {result.answer}
            {result.llm.error && ` (reason: ${result.llm.error})`}
          </p>
          <p>The evidence found for this question is listed below. Try asking again shortly.</p>
        </div>
      ) : (
        <section className="answer-card">
          <div className="answer-card-header">
            <h3>AI-generated recommendation</h3>
            <p className="ai-disclaimer">
              Written by a language model. Verify it against the evidence before acting.
            </p>
          </div>

          <SafetyNotices result={result} />

          {/* Two separate questions: is there documentation, and do the logs fit the report. */}
          {!result.grounded && !blocked && (
            <p className="notice">
              {result.evidence_status?.logs.strength === 'strong' || result.evidence_status?.logs.strength === 'partial' ? (
                <>
                  <strong>No runbook matched this question.</strong> The logs do match the incident (
                  {result.evidence_status.logs.strength} match), so the points below come from the logs, not from
                  your documentation. Add a runbook to get documented steps.
                </>
              ) : patterns.length > 0 ? (
                <>
                  <strong>No runbook matched this question,</strong> and the log messages found are only loosely
                  related. Treat this as general guidance.
                </>
              ) : (
                <>
                  <strong>Insufficient evidence.</strong> No runbook or log evidence matched this question. Treat this
                  as general guidance.
                </>
              )}
            </p>
          )}

          {result.grounding?.used === 'deterministic_fallback' && (
            <p className="notice" role="status">
              <strong>The generated answer was not used</strong> because {result.grounding.fallback_reason}. What you
              see is the rule-based review of the same evidence.
            </p>
          )}

          <FormattedAnswer text={result.answer} />

          {unknown.length > 0 && (
            <p className="notice" role="alert">
              The answer cites {unknown.map((number) => `[${number}]`).join(', ')}, which is not
              among the retrieved sources.
            </p>
          )}

          {result.grounded && (
            <p className="grounding-status">Runbook excerpts were given to the model</p>
          )}
          {result.grounding && result.grounding.used === 'model' && result.grounding.citations > 0 && (
            <p className="grounding-status">
              Citation check: {result.grounding.invalid_citations.length === 0 ? 'every reference names a record that was provided' : `${result.grounding.invalid_citations.length} reference(s) named records that were not provided`}
              {result.grounding.weakly_supported_count > 0 &&
                `; ${result.grounding.weakly_supported_count} cited sentence(s) share few words with the record they cite`}
              . This is a rough check, not proof that the answer is correct.
            </p>
          )}
        </section>
      )}

      {(result.citations.length > 0 || patterns.length > 0) && (
        <section className="evidence" aria-label="Retrieved evidence">
          <h3>Retrieved evidence</h3>
          <p className="ai-disclaimer">
            Found in your files by search, not written by the model. Similarity is a retrieval
            score, not confidence that a source is right. LogLens does not verify that a source
            supports the sentence citing it.
          </p>

          <ul className="evidence-list">
            {result.citations.map((citation) => (
              <li key={citation.chunk_id} className="evidence-item">
                <p className="evidence-title">
                  <span className="evidence-ref">[{citation.source_number}]</span>
                  <span>{citation.document_title}</span>
                </p>
                <p className="evidence-meta">
                  Runbook chunk {citation.chunk_order} · retrieval similarity{' '}
                  {(citation.similarity * 100).toFixed(1)}%
                </p>
                <p className="evidence-status">{citationStatus(citation.source_number)}</p>
              </li>
            ))}

            {patterns.map((pattern) => (
              <li key={pattern.reference} className="evidence-item">
                <p className="evidence-title">
                  <span className="evidence-ref">[{pattern.reference}]</span>
                  <span className={`level level-${pattern.level.toLowerCase()}`}>{pattern.level}</span>
                  <span>{pattern.document_title}</span>
                </p>
                <pre className="log-text">{pattern.message}</pre>
                <p className="evidence-meta">
                  Seen {formatOccurrences(pattern.occurrence_count)}
                  {pattern.line_number !== null && ` · first at line ${pattern.line_number}`}
                  {pattern.latest_timestamp && ` · latest ${formatUtc(pattern.latest_timestamp)}`}
                </p>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => onOpenLog(pattern.document_id, pattern.document_title)}
                >
                  Open log file
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  )
}

export default AiAnswer
