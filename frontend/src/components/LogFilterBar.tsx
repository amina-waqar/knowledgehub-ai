import { useEffect, useState } from 'react'

import { NO_FILTERS, type LogFilters } from '../logQuery'
import { LOG_LEVELS } from '../types/Log'

export const SEARCH_DEBOUNCE_MS = 300

type LogFilterBarProps = {
  filters: LogFilters
  services: string[]
  onChange: (changes: Partial<LogFilters>) => void
}

// The search box keeps its own text, so typing re-renders only this bar and
// the table below is left alone until the search is actually sent.
function LogFilterBar({ filters, services, onChange }: LogFilterBarProps) {
  const [search, setSearch] = useState(filters.q)

  useEffect(() => {
    if (search.trim() === filters.q) {
      return
    }
    const timer = setTimeout(() => onChange({ q: search.trim() }), SEARCH_DEBOUNCE_MS)
    return () => clearTimeout(timer)
  }, [search, filters.q, onChange])

  function toggleLevel(level: string) {
    onChange({
      levels: filters.levels.includes(level)
        ? filters.levels.filter((item) => item !== level)
        : [...filters.levels, level],
    })
  }

  return (
    <div className="filters" role="search" aria-label="Filter log entries">
      <div className="filters-grid">
        <div className="field field-search">
          <label htmlFor="log-search">Search messages</label>
          <input
            id="log-search"
            className="input"
            type="search"
            maxLength={200}
            placeholder="Search messages..."
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </div>
        <div className="field field-service">
          <label htmlFor="log-service">Service</label>
          <select
            id="log-service"
            className="select"
            value={filters.service}
            onChange={(event) => onChange({ service: event.target.value })}
          >
            <option value="">All services</option>
            {services.map((service) => (
              <option key={service} value={service}>
                {service}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="log-start">From (UTC)</label>
          <input
            id="log-start"
            className="input"
            type="datetime-local"
            value={filters.start}
            onChange={(event) => onChange({ start: event.target.value })}
          />
        </div>
        <div className="field">
          <label htmlFor="log-end">To (UTC)</label>
          <input
            id="log-end"
            className="input"
            type="datetime-local"
            value={filters.end}
            onChange={(event) => onChange({ end: event.target.value })}
          />
        </div>
      </div>

      <div className="filters-row" role="group" aria-label="Severity">
        <span className="filters-label" aria-hidden="true">
          Severity:
        </span>
        {LOG_LEVELS.map((level) => (
          <label key={level} className="check">
            <input
              type="checkbox"
              checked={filters.levels.includes(level)}
              onChange={() => toggleLevel(level)}
            />
            {level}
          </label>
        ))}
      </div>

      <div className="filters-row">
        <label className="check">
          <input
            type="checkbox"
            checked={filters.includeUnparsed}
            onChange={(event) => onChange({ includeUnparsed: event.target.checked })}
          />
          Include unrecognised lines
        </label>
        <label className="check">
          <input
            type="checkbox"
            checked={filters.includeRaw}
            onChange={(event) => onChange({ includeRaw: event.target.checked })}
          />
          Load raw lines
        </label>
        <button
          type="button"
          className="btn btn-sm push"
          onClick={() => {
            setSearch('')
            onChange(NO_FILTERS)
          }}
        >
          Clear filters
        </button>
      </div>
    </div>
  )
}

export default LogFilterBar
