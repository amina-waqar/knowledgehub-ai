import { capitalise, severityTone } from '../format'

type IncidentCardProps = {
  title: string
  description: string | null
  severity: string | null
  status: string
  onSelect: () => void
}

// A real button, so the whole row works from the keyboard too.
function IncidentCard({ title, description, severity, status, onSelect }: IncidentCardProps) {
  return (
    <button type="button" className="incident-row" onClick={onSelect}>
      <span className="incident-row-title">{title}</span>
      {description && (
        // Clamped to a few lines in the list; the full text is in the tooltip and on the incident page.
        <span className="incident-row-description" title={description}>
          {description}
        </span>
      )}
      <span className="incident-row-badges">
        {severity && (
          <span className={`badge ${severityTone(severity)}`}>
            Severity: {capitalise(severity)}
          </span>
        )}
        <span className="badge">Status: {capitalise(status)}</span>
      </span>
    </button>
  )
}

export default IncidentCard
