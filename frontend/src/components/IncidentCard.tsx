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
      {description && <span className="incident-row-description">{description}</span>}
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
