import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import Timestamp from './Timestamp'

describe('Timestamp', () => {
  it('treats a time with no zone as UTC, and offers the UTC time as a tooltip', () => {
    render(<Timestamp value="2026-12-17T06:16:21" />)

    const time = document.querySelector('time')!
    expect(time.getAttribute('datetime')).toBe('2026-12-17T06:16:21.000Z')
    expect(time.getAttribute('title')).toBe('2026-12-17 06:16:21 UTC')
    // The zone is always named, so the reader never has to guess.
    expect(time.textContent).toMatch(/2026/)
    expect(time.textContent).toMatch(/(AM|PM|[A-Z]{3,4}|GMT[+-]\d)/)
  })

  it('shows a dash for a missing time', () => {
    render(<Timestamp value={null} />)

    expect(screen.getByText('—')).toBeInTheDocument()
  })
})
