import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import App from './App'
import { noEvidence, signedInApi } from './test/fixtures'
import { method } from './test/mockFetch'

const incident = (id: number, title: string) => ({
  id, title, description: null, status: 'open', severity: null,
  created_at: '2026-12-01T10:00:00Z', started_at: null, creator_id: 1,
})

const item = {
  reference: 'L1', message: 'Connection pool exhausted: 91 of 100 in use', level: 'ERROR', occurrence_count: 30,
  document_id: 7, document_title: 'Checkout log', latest_timestamp: '2024-06-01T10:40:00Z', line_number: 4,
  entry_id: 4, window_occurrences: 28, services: ['orders-service'], analysed: true,
  reasons: ['matches pool, exhausted', '28 of its 30 occurrences fall in the suspected window'],
  related_via: [], representatives: [{ entry_id: 4, timestamp: '2024-06-01T10:05:00Z', service: 'orders-service',
    document_id: 7, line_number: 4, message: 'Connection pool exhausted: 91 of 100 in use' }],
}

const found = (strength: 'strong' | 'partial', extra: object = {}) => ({
  incident_id: 1,
  investigation: {
    ...noEvidence.investigation,
    strength,
    earliest_sign: '2024-06-01T10:05:00Z',
    services_in_evidence: [{ service: 'orders-service', entries: 30 }],
    missing: ['No start time is known, so the evidence could not be narrowed to a time period.'],
    assessment: {
      observations: ['[1] ERROR "Connection pool exhausted" was logged 30 times, 28 of them in the suspected period.'],
      explanations: [
        { explanation: 'The database may be running out of connections.', supported_by: [1], check: 'Compare connections.', rival: true },
        { explanation: 'A cache may be slow or unreachable.', supported_by: [1], check: 'Check the cache.', rival: true },
      ],
      competing: true,
      conflicts: ['The description names auth-service, but it logged no warnings or errors in the suspected period.'],
      next_steps: ['Compare open database connections with the configured limit.'],
    },
    ...extra,
  },
  log_evidence: [item],
})

function open(evidence: unknown, incidents = [incident(1, 'Outage')]) {
  const fetchMock = signedInApi((url, init) => {
    if (url === '/incidents' && method(init) === 'GET') return { body: { count: incidents.length, incidents } }
    const match = /^\/incidents\/(\d+)$/.exec(url)
    if (match) return { body: incidents.find((entry) => entry.id === Number(match[1])) }
    if (/^\/incidents\/\d+\/evidence$/.test(url)) return typeof evidence === 'function' ? evidence(url) : { body: evidence }
    if (url.startsWith('/logs/7/entries')) {
      return { body: { document_id: 7, limit: 50, offset: 0, count: 0, next_offset: null, entries: [] } }
    }
    return undefined
  })
  render(<App />)
  return fetchMock
}

describe('What we found in your logs', () => {
  it('says what appears to be happening, when it started, where, and what is unknown', async () => {
    open(found('strong'))
    await userEvent.click(await screen.findByText('Outage'))

    const region = await screen.findByRole('region', { name: 'What we found in your logs' })
    expect(await within(region).findByText(/Strong match/)).toBeInTheDocument()
    expect(within(region).getByText('Connection pool exhausted: 91 of 100 in use')).toBeInTheDocument()
    expect(region).toHaveTextContent('2024-06-01 10:05:00 UTC (earliest sign in these logs)')
    expect(region).toHaveTextContent('orders-service')
    expect(region).toHaveTextContent('Seen 30 times · 28 in the suspected period')
    expect(region).toHaveTextContent('What the logs show')
    expect(region).toHaveTextContent('Possible explanations')
    expect(region).toHaveTextContent('More than one of these fits the evidence about equally well')
    expect(region).toHaveTextContent('Evidence that does not fit together')
    expect(region).toHaveTextContent('auth-service, but it logged no warnings')
    expect(region).toHaveTextContent('What to check next')
    expect(region).toHaveTextContent('Compare open database connections')
    expect(region).toHaveTextContent('What is still unknown')
    expect(region).toHaveTextContent('No start time is known')
    expect(region).toHaveTextContent('Scores rank evidence against each other')
  })

  it('keeps the reasons behind a disclosure and calls a partial match a lead', async () => {
    open(found('partial'))
    await userEvent.click(await screen.findByText('Outage'))

    expect(await screen.findByText(/Partial match: treat these as leads/)).toBeInTheDocument()
    await userEvent.click(screen.getByText('Why this was chosen'))
    expect(screen.getByText('matches pool, exhausted')).toBeVisible()
  })

  it('opens the log from the evidence and comes back to the incident', async () => {
    open(found('strong'))
    await userEvent.click(await screen.findByText('Outage'))

    await userEvent.click(await screen.findByRole('button', { name: 'Open log file' }))
    expect(screen.getByRole('heading', { level: 1, name: 'Checkout log' })).toBeInTheDocument()
    await userEvent.click(within(screen.getByRole('navigation', { name: 'Breadcrumb' })).getByRole('button', { name: 'Outage' }))

    expect(screen.getByRole('region', { name: 'What we found in your logs' })).toBeVisible()
  })

  it('says plainly when nothing matched and what would help', async () => {
    open({ ...noEvidence, investigation: { ...noEvidence.investigation, missing: ['No service was named.'] } })
    await userEvent.click(await screen.findByText('Outage'))

    expect(await screen.findByText(/No log messages matched this incident well enough/)).toBeInTheDocument()
    expect(screen.getByText('No service was named.')).toBeInTheDocument()
    expect(screen.queryByRole('list', { name: 'Log evidence' })).not.toBeInTheDocument()
  })

  it('still renders when the response carries an empty assessment object', async () => {
    open({ ...noEvidence, investigation: { ...noEvidence.investigation, assessment: {} } })
    await userEvent.click(await screen.findByText('Outage'))

    expect(await screen.findByText(/No log messages matched this incident well enough/)).toBeInTheDocument()
  })

  it('shows a loading state, then an error with a way to retry', async () => {
    let calls = 0
    open(() => {
      calls += 1
      return calls === 1 ? { status: 500, body: { detail: 'The search failed.' } } : { body: found('strong') }
    })
    await userEvent.click(await screen.findByText('Outage'))

    expect(await screen.findByText(/Could not search the logs: The search failed\./)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))

    expect(await screen.findByText(/Strong match/)).toBeInTheDocument()
  })

  it('never shows one incident’s evidence on another', async () => {
    open(
      (url: string) =>
        url.includes('/incidents/1/')
          ? { body: found('strong') }
          : { body: { ...noEvidence, incident_id: 2 } },
      [incident(1, 'Outage'), incident(2, 'Other')]
    )
    await userEvent.click(await screen.findByText('Outage'))
    expect(await screen.findByText(/Strong match/)).toBeInTheDocument()

    await userEvent.click(
      within(screen.getByRole('navigation', { name: 'Breadcrumb' })).getByRole('button', { name: 'Incidents' })
    )
    await userEvent.click(await screen.findByText('Other'))

    expect(await screen.findByText(/No log messages matched/)).toBeInTheDocument()
    expect(screen.queryByText('Connection pool exhausted: 91 of 100 in use')).not.toBeInTheDocument()
  })
})

describe('After a question', () => {
  it('folds the summary away so the evidence is not listed twice', async () => {
    const ask = { incident_id: 1, question_log_id: 5, question: 'why', answer: 'Check the pool.', citations: [], grounded: false,
      llm: { provider: 'ollama', model: 'm', degraded: false, error: null },
      retrieval: { backend: 'python', threshold: 0.35, chunks_used: 0, historical_log_patterns_used: 1 },
      historical_log_patterns: [item], message: '' }
    signedInApi((url, init) => {
      if (url === '/incidents' && method(init) === 'GET') return { body: { count: 1, incidents: [incident(1, 'Outage')] } }
      if (url === '/incidents/1') return { body: incident(1, 'Outage') }
      if (url === '/incidents/1/evidence') return { body: found('strong') }
      if (url.startsWith('/incidents/1/ask')) return { body: ask }
      return undefined
    })
    render(<App />)
    await userEvent.click(await screen.findByText('Outage'))
    expect(await screen.findByRole('list', { name: 'Log evidence' })).toBeVisible()

    await userEvent.type(screen.getByLabelText('Ask a question about this incident'), 'why')
    await userEvent.click(screen.getByRole('button', { name: 'Ask AI' }))
    await screen.findByText('Check the pool.')

    expect(screen.getByRole('list', { name: 'Log evidence' })).not.toBeVisible()
    await userEvent.click(screen.getByText('What we found in your logs (before the question)'))
    expect(screen.getByRole('list', { name: 'Log evidence' })).toBeVisible()
    expect(screen.getAllByText('Connection pool exhausted: 91 of 100 in use').length).toBeGreaterThan(1)
  })
})

describe('New incident start time', () => {
  it('sends the start time as an exact moment only when one is given', async () => {
    const fetchMock = signedInApi((url, init) => {
      if (url === '/incidents' && method(init) === 'POST') return { status: 201, body: incident(1, 'Slow') }
      if (url === '/incidents/1') return { body: incident(1, 'Slow') }
      return undefined
    })
    render(<App />)

    await userEvent.type(await screen.findByLabelText('Title'), 'Slow')
    await userEvent.click(screen.getByText('More details (optional)'))
    await userEvent.type(screen.getByLabelText(/When did it start/), '2024-06-01T10:00')
    await userEvent.click(screen.getByRole('button', { name: 'Create Incident' }))

    await screen.findByRole('heading', { level: 1, name: 'Slow' })
    const post = fetchMock.mock.calls.find(([url, init]) => url === '/incidents' && method(init as RequestInit) === 'POST')!
    const body = JSON.parse((post[1] as RequestInit).body as string)
    expect(new Date(body.started_at).toISOString()).toBe(body.started_at)
    expect(body.started_at).toBe(new Date('2024-06-01T10:00').toISOString())
  })
})
