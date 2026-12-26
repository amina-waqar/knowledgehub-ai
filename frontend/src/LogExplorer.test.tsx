import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import App from './App'
import { deferred, entries, entry, signedInApi, summary } from './test/fixtures'
import { method, type MockReply } from './test/mockFetch'

type Calls = { mock: { calls: unknown[][] } }

function entryRequests(fetchMock: Calls) {
  return fetchMock.mock.calls
    .map(([url]) => String(url))
    .filter((url) => url.startsWith('/logs/7/entries'))
    .map((url) => new URLSearchParams(url.split('?')[1]))
}

async function openExplorer() {
  render(<App />)
  await userEvent.click(await screen.findByRole('button', { name: 'Documents' }))
  await userEvent.click(await screen.findByRole('button', { name: 'Explore entries' }))
}

describe('log explorer', () => {
  it('asks for one page, with raw lines left out', async () => {
    const fetchMock = signedInApi((url) =>
      url.startsWith('/logs/7/entries')
        ? { body: entries([entry(1, 'payment failed')], null, 1) }
        : undefined
    )

    await openExplorer()

    expect(await screen.findByText('payment failed')).toBeInTheDocument()
    expect(screen.getByText('Showing 1–1 of 1 entries')).toBeInTheDocument()
    expect(screen.getByText('checkout.log')).toBeInTheDocument()
    expect(screen.queryByText('Raw line')).not.toBeInTheDocument()
    const [first, ...rest] = entryRequests(fetchMock)
    expect(rest).toEqual([])
    expect([first.get('limit'), first.get('offset'), first.get('include_raw')]).toEqual(['50', '0', null])
  })

  it('sends one search after typing stops, not one per key', async () => {
    const fetchMock = signedInApi((url) =>
      url.startsWith('/logs/7/entries') ? { body: entries([entry(1, 'x')], null, 1) } : undefined
    )
    await openExplorer()
    await screen.findByText('Showing 1–1 of 1 entries')

    await userEvent.type(screen.getByLabelText('Search messages'), 'gateway')

    await waitFor(() => expect(entryRequests(fetchMock)).toHaveLength(2))
    await new Promise((done) => setTimeout(done, 400))
    expect(entryRequests(fetchMock)).toHaveLength(2)
    expect(entryRequests(fetchMock)[1].get('q')).toBe('gateway')
  })

  it('filters by severity, service and time', async () => {
    const fetchMock = signedInApi((url) =>
      url.startsWith('/logs/7/entries') ? { body: entries([], null, 0) } : undefined
    )
    await openExplorer()
    await screen.findByText('No entries match these filters.')

    await userEvent.click(screen.getByLabelText('ERROR'))
    await userEvent.click(screen.getByLabelText('FATAL'))
    await userEvent.selectOptions(screen.getByLabelText('Service'), 'cart')
    await userEvent.type(screen.getByLabelText('From (UTC)'), '2026-12-01T09:00')

    await waitFor(() => {
      const last = entryRequests(fetchMock).at(-1)!
      expect(last.getAll('level')).toEqual(['ERROR', 'FATAL'])
      expect(last.get('service')).toBe('cart')
      expect(last.get('start')).toBe('2026-12-01T09:00')
    })
  })

  it('includes the whole of the chosen end minute', async () => {
    const fetchMock = signedInApi((url) =>
      url.startsWith('/logs/7/entries') ? { body: entries([], null, 0) } : undefined
    )
    await openExplorer()

    await userEvent.type(await screen.findByLabelText('To (UTC)'), '2026-12-01T09:59')

    await waitFor(() =>
      expect(entryRequests(fetchMock).at(-1)!.get('end')).toBe('2026-12-01T09:59:59.999999')
    )
  })

  it('does not request an impossible time range', async () => {
    const fetchMock = signedInApi((url) =>
      url.startsWith('/logs/7/entries') ? { body: entries([], null, 0) } : undefined
    )
    await openExplorer()
    await userEvent.type(await screen.findByLabelText('From (UTC)'), '2026-12-02T09:00')
    await userEvent.type(screen.getByLabelText('To (UTC)'), '2026-12-01T09:00')

    expect(screen.getByText('“From” must not be later than “To”.')).toBeInTheDocument()
    expect(entryRequests(fetchMock).some((params) => params.get('end')?.startsWith('2026-12-01T09:00'))).toBe(false)
  })

  it('pages with next_offset and starts again when a filter changes', async () => {
    // The server cut the first page short: the next one starts at 30, not 50.
    const fetchMock = signedInApi((url) => {
      if (!url.startsWith('/logs/7/entries')) return undefined
      const offset = new URLSearchParams(url.split('?')[1]).get('offset')
      return {
        body:
          offset === '0'
            ? entries([entry(1, 'first page')], 30, 120)
            : entries([entry(31, 'second page')]),
      }
    })
    await openExplorer()
    await screen.findByText('first page')

    await userEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText('second page')).toBeInTheDocument()
    expect(screen.getByText('Showing 31–31 of 120 entries')).toBeInTheDocument()
    expect(screen.getByText('Page 2')).toBeInTheDocument()
    expect(entryRequests(fetchMock).at(-1)!.get('offset')).toBe('30')
    expect(entryRequests(fetchMock).at(-1)!.get('include_total')).toBeNull()
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled()

    await userEvent.click(screen.getByRole('button', { name: 'Previous' }))
    await screen.findByText('first page')
    await userEvent.click(screen.getByRole('button', { name: 'Next' }))
    await screen.findByText('second page')
    const before = entryRequests(fetchMock).length

    await userEvent.click(screen.getByLabelText('ERROR'))
    await screen.findByText('first page')

    const after = entryRequests(fetchMock).slice(before)
    expect(after.map((params) => params.get('offset'))).toEqual(['0'])
  })

  it('never shows an older answer over a newer one', async () => {
    const slow = deferred()
    const fetchMock = signedInApi((url): MockReply | Promise<MockReply> | undefined => {
      if (!url.startsWith('/logs/7/entries')) return undefined
      const levels = new URLSearchParams(url.split('?')[1]).getAll('level')
      if (levels.join() === 'ERROR') return slow.promise
      return { body: entries([entry(levels.length, levels.join() || 'everything')], null, 1) }
    })
    await openExplorer()
    await screen.findByText('everything')

    await userEvent.click(screen.getByLabelText('ERROR'))
    await userEvent.click(screen.getByLabelText('WARN'))
    await screen.findByText('ERROR,WARN')
    slow.resolve({ body: entries([entry(99, 'stale answer')], null, 1) })
    await new Promise((done) => setTimeout(done, 30))

    expect(screen.queryByText('stale answer')).not.toBeInTheDocument()
    const stale = fetchMock.mock.calls.find(([url]) => String(url).includes('level=ERROR&include'))!
    expect((stale[1] as RequestInit).signal!.aborted).toBe(true)
  })

  it('shows log text as text, never as markup', async () => {
    signedInApi((url) =>
      url.startsWith('/logs/7/entries')
        ? { body: entries([entry(1, '<img src=x onerror=alert(1)>')], null, 1) }
        : undefined
    )

    await openExplorer()

    expect(await screen.findByText('<img src=x onerror=alert(1)>')).toBeInTheDocument()
    expect(document.querySelector('img')).toBeNull()
  })

  it('leaves the log when the workspace changes, and drops its late answers', async () => {
    const slow = deferred()
    signedInApi((url, init) =>
      url.startsWith('/logs/7/entries') && method(init) === 'GET' ? slow.promise : undefined
    )
    await openExplorer()
    await screen.findByRole('heading', { level: 1, name: 'Checkout log' })

    await userEvent.selectOptions(screen.getByLabelText('Workspace'), 'Other team')
    slow.resolve({ body: entries([entry(1, 'secret of Acme')], null, 1) })

    expect(await screen.findByText('No documents found.')).toBeInTheDocument()
    expect(screen.queryByText('secret of Acme')).not.toBeInTheDocument()
    expect(screen.queryByText('Checkout log')).not.toBeInTheDocument()

    await userEvent.selectOptions(screen.getByLabelText('Workspace'), 'Acme')
    expect(await screen.findByRole('heading', { level: 1, name: 'Documents' })).toBeInTheDocument()
  })
})

describe('log explorer details', () => {
  const incident = {
    id: 1, title: 'Outage', description: null, status: 'open', severity: null,
    created_at: '2026-12-01T10:00:00Z', creator_id: 1,
  }
  const answer = {
    incident_id: 1, question_log_id: 5, question: 'why', answer: 'Restart the workers [1].',
    safety: { status: 'passed', destructive_commands: [], withheld_evidence: [] },
    citations: [], grounded: false,
    llm: { provider: 'ollama', model: 'm', degraded: false, error: null },
    retrieval: { backend: 'python', threshold: 0.35, chunks_used: 0, historical_log_patterns_used: 1 },
    historical_log_patterns: [{
      reference: 'L1', message: 'payment timeout', level: 'ERROR', occurrence_count: 1, document_id: 7,
      document_title: 'Checkout log', latest_timestamp: null, line_number: 4,
    }],
    message: '',
  }

  function summaryRequests(fetchMock: Calls) {
    return fetchMock.mock.calls.filter(([url]) => String(url) === '/logs/7/summary').length
  }

  const shownDetails = () => [
    screen.getByText('checkout.log'),
    screen.getByText('4.0 KB'),
    screen.getByText('Processed'),
    screen.getByText('120 entries'),
  ]

  it('shows the same file details when opened from the document list', async () => {
    const fetchMock = signedInApi((url) =>
      url.startsWith('/logs/7/entries') ? { body: entries([entry(1, 'x')], null, 1) } : undefined
    )

    await openExplorer()

    await screen.findByText('Showing 1–1 of 1 entries')
    expect(shownDetails()).toHaveLength(4)
    expect(screen.getByText(/Uploaded/)).toHaveTextContent('Dec 1, 2026')
    expect(summaryRequests(fetchMock)).toBe(1)
  })

  it('shows the same file details when opened from an investigation, in one request', async () => {
    const fetchMock = signedInApi((url, init) => {
      if (url === '/incidents' && method(init) === 'GET') return { body: { count: 1, incidents: [incident] } }
      if (url === '/incidents/1') return { body: incident }
      if (url.startsWith('/incidents/1/ask')) return { body: answer }
      if (url.startsWith('/logs/7/entries')) return { body: entries([entry(1, 'x')], null, 1) }
      return undefined
    })
    render(<App />)
    await userEvent.click(await screen.findByText('Outage'))
    await userEvent.type(await screen.findByLabelText('Ask a question about this incident'), 'why')
    await userEvent.click(screen.getByRole('button', { name: 'Ask AI' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Open log file' }))

    await screen.findByText('Showing 1–1 of 1 entries')
    expect(shownDetails()).toHaveLength(4)
    expect(summaryRequests(fetchMock)).toBe(1)
    // Never fetched through the document list: that would be a second, wider request.
    expect(fetchMock.mock.calls.some(([url]) => String(url) === '/documents')).toBe(false)
  })

  it('returns to the investigation with its answer, without asking the model again', async () => {
    const fetchMock = signedInApi((url, init) => {
      if (url === '/incidents' && method(init) === 'GET') return { body: { count: 1, incidents: [incident] } }
      if (url === '/incidents/1') return { body: incident }
      if (url.startsWith('/incidents/1/ask')) return { body: answer }
      if (url.startsWith('/logs/7/entries')) return { body: entries([entry(1, 'x')], null, 1) }
      return undefined
    })
    render(<App />)
    await userEvent.click(await screen.findByText('Outage'))
    await userEvent.type(await screen.findByLabelText('Ask a question about this incident'), 'why')
    await userEvent.click(screen.getByRole('button', { name: 'Ask AI' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Open log file' }))
    await screen.findByText('Showing 1–1 of 1 entries')

    // The way back says where it leads, and the way up to the list is there too.
    const trail = within(screen.getByRole('navigation', { name: 'Breadcrumb' }))
    expect(trail.getByRole('button', { name: 'Incidents' })).toBeInTheDocument()
    await userEvent.click(trail.getByRole('button', { name: 'Outage' }))

    expect(screen.getByText('Restart the workers [1].')).toBeVisible()
    expect(screen.getByLabelText('Ask a question about this incident')).toHaveValue('why')
    expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/ask'))).toHaveLength(1)
  })

  it('leads back to the documents list from a log opened there', async () => {
    signedInApi((url) =>
      url.startsWith('/logs/7/entries') ? { body: entries([entry(1, 'x')], null, 1) } : undefined
    )
    await openExplorer()
    await screen.findByText('Showing 1–1 of 1 entries')

    const trail = within(screen.getByRole('navigation', { name: 'Breadcrumb' }))
    await userEvent.click(trail.getByRole('button', { name: 'Documents' }))

    expect(screen.getByRole('heading', { level: 1, name: 'Documents' })).toBeInTheDocument()
  })

  it('lists every severity that is present, including FATAL and DEBUG', async () => {
    const fetchMock = signedInApi((url) => {
      if (url === '/logs/7/summary') {
        return { body: { ...summary, level_counts: { FATAL: 2, ERROR: 3, WARN: 4, INFO: 5, DEBUG: 6, UNKNOWN: 7 } } }
      }
      return url.startsWith('/logs/7/entries') ? { body: entries([], null, 0) } : undefined
    })
    await openExplorer()

    const breakdown = await screen.findByRole('list', { name: 'Entries by severity' })
    for (const level of ['FATAL', 'ERROR', 'WARN', 'INFO', 'DEBUG', 'UNKNOWN']) {
      expect(breakdown).toHaveTextContent(level)
    }
    expect(fetchMock).toHaveBeenCalled()
  })

  it('keeps every ingestion statistic and says "1 time" in the singular', async () => {
    signedInApi((url) => {
      if (url === '/logs/7/summary') {
        return {
          body: {
            ...summary,
            top_message_clusters: [{ message: 'once', count: 1 }, { message: 'often', count: 9 }],
            ingest_stats: {
              format: 'text', records: 4, physical_lines: 6, blank_lines: 1, merged_lines: 2,
              overflow_records: 0, oversized_lines: 3, levels: {}, parse_status: { parsed: 3, unparsed: 1 },
              flags: {}, redactions: {}, redactions_total: 5,
            },
          },
        }
      }
      return url.startsWith('/logs/7/entries') ? { body: entries([], null, 0) } : undefined
    })
    await openExplorer()

    await userEvent.click(await screen.findByText('Ingestion details'))
    for (const label of [
      'File format', 'Lines read', 'Blank lines', 'Oversized lines', 'Continuation lines merged',
      'Secrets masked', 'Parsing status',
    ]) {
      expect(screen.getByText(label)).toBeInTheDocument()
    }
    expect(screen.getByText('parsed: 3, unparsed: 1')).toBeInTheDocument()

  })

  it('lists recurring problems, grouped, and filters the entries to one of them', async () => {
    const fetchMock = signedInApi((url) => {
      if (url === '/logs/7/clusters') {
        return {
          body: {
            document_id: 7,
            more: false,
            clusters: [
              { template: 'v1:aaaaaaaaaaaaaaaa', analysed: true, level: 'ERROR', count: 9, first_at: '2024-06-01T10:00:00Z',
                last_at: '2024-06-01T11:00:00Z', example_entry_id: 1, example_message: 'Pool exhausted: 91 of 100' },
              { template: null, analysed: false, level: 'WARN', count: 1, first_at: null, last_at: null,
                example_entry_id: 2, example_message: 'old message' },
            ],
          },
        }
      }
      return url.startsWith('/logs/7/entries') ? { body: entries([], null, 0) } : undefined
    })
    await openExplorer()

    await userEvent.click(await screen.findByText('Recurring problems'))
    expect(screen.getByText('Pool exhausted: 91 of 100')).toBeInTheDocument()
    expect(screen.getByText('9 times · ERROR · 2024-06-01 10:00:00 UTC to 2024-06-01 11:00:00 UTC')).toBeInTheDocument()
    expect(screen.getByText(/exact message \(stored before grouping\)/)).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Show these entries' })).toHaveLength(1)

    await userEvent.click(screen.getByRole('button', { name: 'Show these entries' }))

    expect(await screen.findByText(/Filtered to one message group/)).toBeInTheDocument()
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes('template=v1%3Aaaaaaaaaaaaaaaa'))).toBe(true)

    await userEvent.click(screen.getAllByRole('button', { name: 'Show all entries' })[0])
    expect(screen.queryByText(/Filtered to one message group/)).not.toBeInTheDocument()
  })

  it('shows the pattern, not variable identifiers, and labels an inferred service', async () => {
    signedInApi((url) => {
      if (url === '/logs/7/clusters') {
        return {
          body: {
            document_id: 7, more: false, omitted: 3, scope: 'problems',
            clusters: [
              { template: 'v1:bbbbbbbbbbbbbbbb', analysed: true, level: 'ERROR', condition: 'failure', recurring: true, count: 12,
                first_at: null, last_at: null, example_entry_id: 1, example_message: 'GET /api/orders/88231 500',
                pattern: 'GET /api/orders/<ID> 500', service: 'web or gateway access log', service_source: 'inferred' },
            ],
          },
        }
      }
      return url.startsWith('/logs/7/entries') ? { body: entries([], null, 0) } : undefined
    })
    await openExplorer()

    await userEvent.click(await screen.findByText('Recurring problems'))

    expect(screen.getByText('GET /api/orders/<ID> 500')).toBeInTheDocument()
    expect(screen.queryByText(/88231/)).not.toBeInTheDocument()
    expect(screen.getByText(/inferred from the line, not recorded/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Also show 3 routine or one-off message groups' })).toBeInTheDocument()
  })

  it('says so when the recurring problems cannot be loaded', async () => {
    signedInApi((url) => {
      if (url === '/logs/7/clusters') return { status: 500, body: { detail: 'Could not group.' } }
      return url.startsWith('/logs/7/entries') ? { body: entries([], null, 0) } : undefined
    })
    await openExplorer()

    await userEvent.click(await screen.findByText('Recurring problems'))

    expect(await screen.findByText(/Could not group/)).toBeInTheDocument()
  })
})
