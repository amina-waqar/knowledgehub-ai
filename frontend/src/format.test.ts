import { describe, expect, it } from 'vitest'

import {
  formatBytes,
  formatCount,
  formatLocal,
  formatOccurrences,
  formatUtc,
  parseServerTime,
  severityTone,
} from './format'

const LA = { timeZone: 'America/Los_Angeles', locale: 'en-US' }

describe('server timestamps', () => {
  it('reads a time with no zone as UTC, which is what SQLite stored', () => {
    expect(parseServerTime('2026-12-17T06:16:21').toISOString()).toBe('2026-12-17T06:16:21.000Z')
    expect(parseServerTime('2026-12-17 06:16:21.5').toISOString()).toBe('2026-12-17T06:16:21.500Z')
  })

  it.each([
    ['2026-12-17T06:16:21Z', '2026-12-17T06:16:21.000Z'],
    ['2026-12-17T06:16:21+00:00', '2026-12-17T06:16:21.000Z'],
    ['2026-12-16T22:16:21-08:00', '2026-12-17T06:16:21.000Z'],
    ['2026-12-17T11:46:21+05:30', '2026-12-17T06:16:21.000Z'],
  ])('keeps the zone it was given: %s', (value, utc) => {
    expect(parseServerTime(value).toISOString()).toBe(utc)
  })

  it('does not mistake a date for a zone', () => {
    expect(parseServerTime('2026-12-17').toISOString()).toBe('2026-12-17T00:00:00.000Z')
  })
})

describe('time display', () => {
  it('names the zone and converts from UTC', () => {
    expect(formatLocal('2026-12-17T06:16:21', LA)).toBe('Dec 16, 2026, 10:16 PM PST')
    expect(formatLocal('2026-12-17T06:16:21+00:00', LA)).toBe('Dec 16, 2026, 10:16 PM PST')
  })

  it('follows daylight saving time', () => {
    expect(formatLocal('2026-07-01T12:00:00Z', LA)).toBe('Jul 1, 2026, 5:00 AM PDT')
  })

  it('shows the same moment in another zone', () => {
    expect(formatLocal('2026-12-17T06:16:21Z', { timeZone: 'Asia/Karachi', locale: 'en-US' })).toBe(
      'Dec 17, 2026, 11:16 AM GMT+5'
    )
  })

  it('shows log times in UTC whatever the browser zone', () => {
    expect(formatUtc('2024-06-01T10:42:11+00:00')).toBe('2024-06-01 10:42:11 UTC')
    expect(formatUtc('2024-06-01T10:42:11')).toBe('2024-06-01 10:42:11 UTC')
  })

  it('has a placeholder for a missing time and echoes one it cannot read', () => {
    expect(formatLocal(null)).toBe('—')
    expect(formatUtc(undefined)).toBe('—')
    expect(formatLocal('not a time')).toBe('not a time')
  })
})

describe('small formatters', () => {
  it('uses the singular for one', () => {
    expect(formatOccurrences(1)).toBe('1 time')
    expect(formatOccurrences(0)).toBe('0 times')
    expect(formatOccurrences(9)).toBe('9 times')
    expect(formatCount(1, 'entry', 'entries')).toBe('1 entry')
    expect(formatCount(2, 'entry', 'entries')).toBe('2 entries')
    expect(formatCount(1, 'chunk')).toBe('1 chunk')
  })

  it('formats sizes', () => {
    expect(formatBytes(190)).toBe('190 B')
    expect(formatBytes(4096)).toBe('4.0 KB')
    expect(formatBytes(null)).toBe('—')
  })

  it('colours only the serious severities', () => {
    expect([severityTone('critical'), severityTone('high'), severityTone('medium'), severityTone('low')]).toEqual([
      'badge-danger', 'badge-danger', 'badge-warning', '',
    ])
  })
})
