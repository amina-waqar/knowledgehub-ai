import { memo, useState } from 'react'

import { capitalise, formatUtc } from '../format'
import type { LogEntry } from '../types/Log'

// A stored message can be 16,000 characters; show the start until asked.
const PREVIEW_CHARS = 400

const EntryRow = memo(function EntryRow({ entry }: { entry: LogEntry }) {
  const [expanded, setExpanded] = useState(false)
  const long = entry.message.length > PREVIEW_CHARS

  return (
    <tr>
      <td className="numeric">{entry.line_number}</td>
      <td className="nowrap">{formatUtc(entry.timestamp)}</td>
      <td>
        <span className={`level level-${entry.level.toLowerCase()}`}>{entry.level}</span>
      </td>
      <td>{entry.service ?? '—'}</td>
      <td className="message-cell">
        <pre className="log-text">
          {long && !expanded ? `${entry.message.slice(0, PREVIEW_CHARS)}…` : entry.message}
        </pre>
        {long && (
          <button type="button" className="link-button" onClick={() => setExpanded(!expanded)}>
            {expanded ? 'Show less' : 'Show full message'}
          </button>
        )}
        {entry.attributes && Object.keys(entry.attributes).length > 0 && (
          <details>
            <summary>Attributes</summary>
            <pre className="log-text">{JSON.stringify(entry.attributes, null, 2)}</pre>
          </details>
        )}
        {entry.raw != null && (
          <details>
            <summary>Raw line</summary>
            <pre className="log-text">{entry.raw}</pre>
          </details>
        )}
      </td>
      <td className="nowrap">{capitalise(entry.parse_status)}</td>
    </tr>
  )
})

function LogEntryTable({ entries }: { entries: LogEntry[] }) {
  return (
    <div className="table-scroll">
      <table className="log-table">
        <thead>
          <tr>
            <th scope="col">Line</th>
            <th scope="col">Time (UTC)</th>
            <th scope="col">Level</th>
            <th scope="col">Service</th>
            <th scope="col">Message</th>
            <th scope="col">Status</th>
          </tr>
        </thead>
        <tbody>
          {entries.map((entry) => (
            <EntryRow key={entry.id} entry={entry} />
          ))}
        </tbody>
      </table>
    </div>
  )
}

export default memo(LogEntryTable)
