import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import App from './App'
import AiAnswer from './components/AiAnswer'
import { signedInApi } from './test/fixtures'
import { method } from './test/mockFetch'
import type { InvestigationResponse } from './types/Investigation'

const citation = {
  source_number: 1, document_id: 3, document_title: 'DB guide', chunk_id: 30, chunk_order: 0, similarity: 0.61,
}
const pattern = {
  reference: 'L1', message: 'database timeout', level: 'ERROR', occurrence_count: 3, document_id: 7,
  document_title: 'Checkout log', latest_timestamp: null, line_number: 4,
}

function response(overrides: Partial<InvestigationResponse> = {}): InvestigationResponse {
  return {
    incident_id: 1,
    question_log_id: 5,
    question: 'why',
    answer: 'Restart the workers [1].',
    safety: { status: 'passed', destructive_commands: [], withheld_evidence: [] },
    citations: [citation],
    grounded: true,
    llm: { provider: 'ollama', model: 'm', degraded: false, error: null },
    retrieval: { backend: 'python', threshold: 0.35, chunks_used: 1, historical_log_patterns_used: 1 },
    historical_log_patterns: [pattern],
    message: '',
    ...overrides,
  }
}

const show = (overrides: Partial<InvestigationResponse> = {}) =>
  render(<AiAnswer result={response(overrides)} onOpenLog={vi.fn()} />)

describe('AI answer', () => {
  it('separates the recommendation from the retrieved evidence', () => {
    show()

    expect(screen.getByRole('heading', { name: 'AI-generated recommendation' })).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Retrieved evidence' })).toHaveTextContent('database timeout')
    expect(screen.getByText('Cited by the answer (unverified)')).toBeInTheDocument()
    expect(screen.getByText(/does not verify that a source supports/)).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it.each([
    ['blocked', 'Answer withheld by the safety check.'],
    ['command_removed', 'A destructive command was removed from this answer.'],
    ['warning', 'This answer contains a destructive command from a runbook.'],
  ] as const)('announces a %s answer', (status, text) => {
    show({ safety: { status, destructive_commands: [], withheld_evidence: [] } })

    expect(screen.getByRole('alert')).toHaveTextContent(text)
  })

  it('says which evidence held text aimed at an AI', () => {
    show({ safety: { status: 'passed', destructive_commands: [], withheld_evidence: ['incident', '1', 'L1'] } })

    expect(screen.getByRole('alert')).toHaveTextContent(
      'the incident description, runbook source [1], log pattern L1'
    )
  })

  it('flags a citation number that matches no source', () => {
    show({ answer: 'See [1] and [2].' })

    expect(screen.getByRole('alert')).toHaveTextContent('[2], which is not among the retrieved sources')
  })

  it('does not present an unavailable model as advice', () => {
    show({
      answer: 'The language model could not be reached, so no analysis was generated.',
      llm: { provider: 'mock', model: 'mock', degraded: true, error: 'timeout' },
    })

    expect(screen.getByRole('alert')).toHaveTextContent('there is no AI analysis')
    expect(screen.getByRole('alert')).toHaveTextContent('reason: timeout')
    expect(screen.queryByRole('heading', { name: 'AI-generated recommendation' })).not.toBeInTheDocument()
    expect(screen.queryByText('Cited by the answer (unverified)')).not.toBeInTheDocument()
  })

  it('keeps the evidence visible, and says no answer exists, when the model is unavailable', () => {
    show({
      answer: 'The language model could not be reached, so no analysis was generated.',
      llm: { provider: 'mock', model: 'mock', degraded: true, error: null },
    })

    const evidence = screen.getByRole('region', { name: 'Retrieved evidence' })
    expect(evidence).toHaveTextContent('DB guide')
    expect(evidence).toHaveTextContent('database timeout')
    expect(evidence).toHaveTextContent('No answer was generated')
    expect(evidence).not.toHaveTextContent('Not cited by the answer')
    expect(screen.queryByRole('heading', { name: 'AI-generated recommendation' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Open log file' })).toBeInTheDocument()
  })

  it('labels similarity as a retrieval score, not as confidence', () => {
    show()

    expect(screen.getByText(/retrieval similarity 61\.0%/)).toBeInTheDocument()
    expect(screen.getByText(/not confidence that a source is right/)).toBeInTheDocument()
  })

  it('names a source the answer does not cite, when there is an answer', () => {
    show({ answer: 'Restart the workers.' })

    expect(screen.getByText('Not cited by the answer')).toBeInTheDocument()
  })

  it('does not call a source cited when the answer was withheld', () => {
    show({ safety: { status: 'blocked', destructive_commands: [], withheld_evidence: [] } })

    expect(screen.getByText('Answer withheld')).toBeInTheDocument()
    expect(screen.queryByText('Cited by the answer (unverified)')).not.toBeInTheDocument()
  })

  it('shows an invalid citation warning next to the formatted answer, keeping the text', () => {
    show({ answer: '1. Restart the **workers** [2].' })

    expect(screen.getByRole('alert')).toHaveTextContent('[2], which is not among the retrieved sources')
    expect(screen.getByText('workers').tagName).toBe('STRONG')
    expect(screen.getByText('workers').closest('ol')).toHaveTextContent('Restart the workers [2].')
  })

  it('formats paragraphs, headings, lists and code', () => {
    show({
      answer: '## Likely cause\n\nThe pool is full.\n\n1. Check `pool_size`\n2. Restart\n\n- one\n- two\n\n```\nSELECT 1;\n```',
    })

    const answer = screen.getByRole('heading', { name: 'Likely cause' }).parentElement!
    expect(within(answer).getByText('The pool is full.').tagName).toBe('P')
    expect(within(answer).getByText('pool_size').tagName).toBe('CODE')
    expect(within(answer).getAllByRole('list')).toHaveLength(2)
    expect(within(answer).getAllByRole('listitem')).toHaveLength(4)
    expect(within(answer).getByText('SELECT 1;').closest('pre')).not.toBeNull()
  })

  it.each([
    ['a script tag', '<script>alert(1)</script>'],
    ['an image with a handler', '<img src=x onerror=alert(1)>'],
    ['an iframe', '<iframe src="javascript:alert(1)"></iframe>'],
    ['a markdown link', '[click me](javascript:alert(1))'],
    ['an autolink', '<https://evil.invalid/steal>'],
    ['a markdown image', '![x](https://evil.invalid/track.png)'],
    ['an event attribute in bold', '**<b onclick="alert(1)">x</b>**'],
  ])('shows %s as text and makes nothing of it', (_name, payload) => {
    const { container } = show({ answer: `Before\n\n${payload}\n\nAfter` })

    expect(container.querySelector('script, img, iframe, a, b, [onclick], [onerror], [href], [src]')).toBeNull()
    expect(container.textContent).toContain(payload.replace(/\*\*/g, ''))
  })

  it.each([
    [[pattern], 'the log messages found are only loosely related'],
    [[], 'No runbook or log evidence matched'],
  ])('says when the evidence is insufficient', (patterns, text) => {
    show({ grounded: false, citations: [], historical_log_patterns: patterns, answer: 'Check things.' })

    expect(screen.getByText(/No runbook matched|Insufficient evidence/).parentElement).toHaveTextContent(text)
  })

  it('does not call strong log evidence insufficient just because no runbook exists', () => {
    show({
      grounded: false, citations: [], historical_log_patterns: [pattern], answer: 'Check things.',
      evidence_status: { runbooks: { available: false, excerpts_used: 0 }, logs: { strength: 'strong', records_used: 1 } },
    })

    expect(screen.queryByText(/Insufficient evidence/)).not.toBeInTheDocument()
    expect(screen.getByText(/The logs do match the incident/)).toBeInTheDocument()
  })

  it('says when the generated answer was replaced by the rule-based review', () => {
    show({
      answer: 'What the logs show: ...',
      grounding: { used: 'deterministic_fallback', fallback_reason: 'the answer cites records that were not in the evidence',
        claims: 3, citations: 2, invalid_citations: ['L9'], uncited_factual_count: 0, weakly_supported_count: 0, supported_share: null, support_method: '' },
    })

    expect(screen.getByText(/The generated answer was not used/)).toBeInTheDocument()
  })

  it('renders model output as text, never as markup', () => {
    show({ answer: '<script>alert(1)</script> <a href="http://x.invalid">fix</a>' })

    expect(screen.getByText(/<script>alert/)).toBeInTheDocument()
    expect(document.querySelector('script, a')).toBeNull()
  })

  it('keeps the answer while a log from the evidence is open', async () => {
    const incident = {
      id: 1, title: 'Outage', description: null, status: 'open', severity: null,
      created_at: '2026-12-01T10:00:00Z', creator_id: 1,
    }
    signedInApi((url, init) => {
      if (url === '/incidents' && method(init) === 'GET') return { body: { count: 1, incidents: [incident] } }
      if (url === '/incidents/1') return { body: incident }
      if (url.startsWith('/incidents/1/ask')) return { body: response() }
      if (url.startsWith('/logs/7/entries')) {
        return { body: { document_id: 7, limit: 50, offset: 0, count: 0, next_offset: null, entries: [] } }
      }
      return undefined
    })
    render(<App />)
    await userEvent.click(await screen.findByText('Outage'))
    await userEvent.type(await screen.findByLabelText('Ask a question about this incident'), 'why')
    await userEvent.click(screen.getByRole('button', { name: 'Ask AI' }))

    await userEvent.click(await screen.findByRole('button', { name: 'Open log file' }))
    expect(screen.getByRole('heading', { level: 1, name: 'Checkout log' })).toBeInTheDocument()
    await userEvent.click(
      within(screen.getByRole('navigation', { name: 'Breadcrumb' })).getByRole('button', { name: 'Outage' })
    )

    expect(screen.getByText('Restart the workers [1].')).toBeVisible()
  })

  it('asks once, shows a waiting state, and can stop waiting', async () => {
    const incident = {
      id: 1, title: 'Outage', description: null, status: 'open', severity: null,
      created_at: '2026-12-01T10:00:00Z', creator_id: 1,
    }
    const fetchMock = signedInApi((url, init) => {
      if (url === '/incidents' && method(init) === 'GET') return { body: { count: 1, incidents: [incident] } }
      if (url === '/incidents/1') return { body: incident }
      if (url.startsWith('/incidents/1/ask')) return new Promise(() => {})
      return undefined
    })
    render(<App />)
    await userEvent.click(await screen.findByText('Outage'))
    await userEvent.type(await screen.findByLabelText('Ask a question about this incident'), 'why')

    await userEvent.click(screen.getByRole('button', { name: 'Ask AI' }))

    expect(screen.getByRole('status')).toHaveTextContent('waiting for the model')
    expect(screen.getByRole('button', { name: 'Investigating...' })).toBeDisabled()
    const asks = fetchMock.mock.calls.filter(([url]) => String(url).includes('/ask'))
    expect(asks).toHaveLength(1)

    await userEvent.click(screen.getByRole('button', { name: 'Stop waiting' }))

    expect((asks[0][1] as RequestInit).signal!.aborted).toBe(true)
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ask AI' })).toBeEnabled()
  })
})
