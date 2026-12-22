// The API sends some timestamps without a zone: SQLite hands back what it
// stored, and it stores UTC. A browser reads such a string as local time, which
// shows it hours early or late. A time with no zone is therefore taken as UTC.
// Times that carry an offset (log entries, PostgreSQL) are used as they are.
const ZONE_AT_END = /(Z|[+-]\d{2}(:?\d{2})?)$/i

export function parseServerTime(value: string): Date {
  const text = value.trim().replace(' ', 'T')
  const time = text.split('T')[1]
  return new Date(time !== undefined && !ZONE_AT_END.test(time) ? `${text}Z` : text)
}

// Log times are shown in UTC, the zone the time filters use.
export function formatUtc(value: string | null | undefined): string {
  if (!value) {
    return '—'
  }
  const moment = parseServerTime(value)
  return Number.isNaN(moment.getTime())
    ? value
    : moment.toISOString().replace('T', ' ').replace(/(\.000)?Z$/, ' UTC')
}

type LocalOptions = { timeZone?: string; locale?: string }

// When something happened in the app (an upload, an incident), in the
// viewer's own time zone, with the zone named so it is never a guess.
export function formatLocal(value: string | null | undefined, options: LocalOptions = {}): string {
  if (!value) {
    return '—'
  }
  const moment = parseServerTime(value)
  if (Number.isNaN(moment.getTime())) {
    return value
  }
  return new Intl.DateTimeFormat(options.locale, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    timeZoneName: 'short',
    timeZone: options.timeZone,
  }).format(moment)
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) {
    return '—'
  }
  if (bytes < 1024) {
    return `${bytes} B`
  }
  return bytes < 1024 * 1024
    ? `${(bytes / 1024).toFixed(1)} KB`
    : `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

export function formatCount(count: number, singular: string, plural = `${singular}s`): string {
  return `${count.toLocaleString()} ${count === 1 ? singular : plural}`
}

export function formatOccurrences(count: number): string {
  return formatCount(count, 'time')
}

export function capitalise(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1)
}

// Badge colour for an incident's severity. The badge always says the word too.
export function severityTone(severity: string): string {
  return severity === 'critical' || severity === 'high'
    ? 'badge-danger'
    : severity === 'medium'
      ? 'badge-warning'
      : ''
}
