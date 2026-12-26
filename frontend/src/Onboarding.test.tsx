import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import App from './App'
import { noEvidence, signedInApi } from './test/fixtures'
import { method } from './test/mockFetch'

const incident = {
  id: 1, title: 'Outage', description: null, status: 'open', severity: null,
  created_at: '2026-12-01T10:00:00Z', started_at: null, creator_id: 1,
}

function openWith(incidents: object[], evidence: object = noEvidence) {
  const fetchMock = signedInApi((url, init) => {
    if (url === '/incidents' && method(init) === 'GET') return { body: { count: incidents.length, incidents } }
    if (url === '/incidents/1') return { body: incident }
    if (/^\/incidents\/\d+\/evidence$/.test(url)) return { body: evidence }
    return undefined
  })
  render(<App />)
  return fetchMock
}

describe('first-time guidance', () => {
  it('guides a workspace with no incidents and offers a clearly labelled sample', async () => {
    const fetchMock = openWith([])

    const guide = await screen.findByRole('region', { name: 'Getting started' })
    expect(guide).toHaveTextContent('Upload your log files')
    expect(guide).toHaveTextContent('Describe the problem')

    await userEvent.click(within(guide).getByRole('button', { name: 'See a sample investigation' }))

    const sample = screen.getByRole('region', { name: 'Sample investigation' })
    expect(sample).toHaveTextContent('This is an invented example')
    expect(sample).toHaveTextContent('orders-db')
    // The sample is fixed text: it asks the server for nothing and creates nothing.
    expect(fetchMock.mock.calls.some(([url, init]) => String(url).includes('/evidence') || method(init as RequestInit) === 'POST')).toBe(false)
  })

  it('does not show the guide once the workspace has an incident', async () => {
    openWith([incident])

    await screen.findByText('Outage')

    expect(screen.queryByRole('region', { name: 'Getting started' })).not.toBeInTheDocument()
  })

  it('offers optional time and area, and adds the area to the description sent', async () => {
    const fetchMock = openWith([incident])
    await screen.findByText('Outage')

    await userEvent.type(screen.getByLabelText('Title'), 'Checkout broken')
    await userEvent.type(screen.getByLabelText('Description'), 'customers cannot pay')
    await userEvent.click(screen.getByText('More details (optional)'))
    await userEvent.type(screen.getByLabelText('Which part is affected? (optional)'), 'checkout')
    await userEvent.click(screen.getByRole('button', { name: 'Create Incident' }))

    const post = fetchMock.mock.calls.find(([url, init]) => url === '/incidents' && method(init as RequestInit) === 'POST')
    expect(JSON.parse(String((post?.[1] as RequestInit).body)).description).toBe('customers cannot pay\nAffected area: checkout')
  })
})

describe('what we found: new information', () => {
  const extra = {
    investigation: {
      ...noEvidence.investigation,
      strength: 'partial',
      earliest_sign: '2024-06-01T10:04:10Z',
      services_in_evidence: [{ service: 'orders-db', entries: 5 }],
      timeline: {
        reported_start: '2024-06-01T10:05:00Z', search_window: noEvidence.investigation.window,
        earliest_relevant_event: '2024-06-01T10:04:10Z', inferred_onset: '2024-06-01T10:04:10Z',
        history_outside_window: 12, note: '',
      },
      notices: [{ kind: 'instructions_to_ai', message: '', occurrences: 2, document_id: 7, document_title: 'app.log', line_number: 9, note: '' }],
      follow_up_questions: [{ id: 'when', question: 'Roughly when did it start?', why: 'Without a time the logs cannot be narrowed.' }],
      assessment: { observations: ['[1] pool exhausted'], explanations: [], competing: false, conflicts: [], next_steps: [] },
    },
    log_evidence: [{
      reference: 'L1', message: 'Pool exhausted', level: 'ERROR', occurrence_count: 5, document_id: 7, document_title: 'app.log',
      latest_timestamp: null, line_number: 1, entry_id: 1, reasons: ['', '  ', 'matches pool'],
      relationship: { kind: 'inferred', basis: 'it names the same database' },
    }],
  }

  it('separates reported start, earliest event and inferred onset, and raises a security notice', async () => {
    openWith([incident], extra)
    await userEvent.click(await screen.findByText('Outage'))

    const region = await screen.findByRole('region', { name: 'What we found in your logs' })
    expect(await within(region).findByText(/Security notice/)).toBeInTheDocument()
    expect(region).toHaveTextContent('You reported')
    expect(region).toHaveTextContent('Earliest related event in the logs')
    expect(region).toHaveTextContent('Likely onset')
    expect(region).toHaveTextContent('12 matching entries occurred outside the searched period')
    expect(region).toHaveTextContent('Roughly when did it start?')
  })

  it('never renders an empty reason and labels inferred links as inferred', async () => {
    openWith([incident], extra)
    await userEvent.click(await screen.findByText('Outage'))
    const region = await screen.findByRole('region', { name: 'What we found in your logs' })

    await userEvent.click(await within(region).findByText('Why this was chosen'))

    const bullets = within(region).getAllByRole('listitem').filter((li) => li.textContent === '')
    expect(bullets).toHaveLength(0)
    expect(region).toHaveTextContent('Inferred link (reasoned from the messages, not proven): it names the same database')
  })
})
