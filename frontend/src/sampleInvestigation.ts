import type { EvidenceResponse } from './types/Investigation'

// A made-up example shown on the "sample investigation" screen. It is a fixed object in the
// application: no request is made, nothing is stored, and it can never mix with a workspace's data.
export const SAMPLE_DESCRIPTION =
  'Customers say they cannot pay at checkout. The page spins and then shows an error. It started around 10:05.'

export const SAMPLE_EVIDENCE: EvidenceResponse = {
  incident_id: 0,
  investigation: {
    strength: 'strong',
    window: { start: '2024-06-01T09:35:00Z', end: '2024-06-01T10:50:00Z', source: 'started_at', is_hypothesis: true },
    services_mentioned: [],
    services_in_evidence: [
      { service: 'orders-db', entries: 42 },
      { service: 'checkout-api', entries: 37 },
    ],
    earliest_sign: '2024-06-01T10:04:10Z',
    missing: ['No runbook was uploaded for the database, so the next steps below come from the logs only.'],
    timeline: {
      reported_start: '2024-06-01T10:05:00Z',
      search_window: { start: '2024-06-01T09:35:00Z', end: '2024-06-01T10:50:00Z', source: 'started_at', is_hypothesis: true },
      earliest_relevant_event: '2024-06-01T10:04:10Z',
      inferred_onset: '2024-06-01T10:04:10Z',
      history_outside_window: 0,
      note: 'The reported start is what the person said. The earliest event and onset come from the logs.',
    },
    follow_up_questions: [],
    assessment: {
      observations: [
        '[1] ERROR "Connection pool exhausted: <NUM> of 100 in use" was logged 42 times, all of them in the search window.',
        '[2] ERROR "Payment request failed: could not get a database connection" was logged 37 times, starting 40 seconds after the first pool message.',
      ],
      explanations: [
        {
          explanation: 'The database may be running out of connections.',
          supported_by: [1, 2],
          check: 'Compare open database connections with the configured limit, and look for slow queries or leaked connections.',
          rival: false,
          support: 1,
          services: ['orders-db', 'checkout-api'],
          conflicts: [],
        },
      ],
      competing: false,
      conflicts: [],
      next_steps: ['Compare open database connections with the configured limit, and look for slow queries or leaked connections.'],
    },
    note: 'This is an invented example. Scores rank evidence against each other. They are not probabilities, and finding related logs does not establish a cause.',
  },
  log_evidence: [
    {
      entry_id: 1, reference: 'L1', message: 'Connection pool exhausted: <NUM> of 100 in use', level: 'ERROR',
      occurrence_count: 42, document_id: 0, document_title: 'orders-db.log (example)', latest_timestamp: '2024-06-01T10:40:00Z',
      line_number: 120, window_occurrences: 42, services: ['orders-db'], analysed: true,
      reasons: ['matches the failing checkout described', 'started within a minute of the reported start'],
    },
    {
      entry_id: 2, reference: 'L2', message: 'Payment request failed: could not get a database connection', level: 'ERROR',
      occurrence_count: 37, document_id: 0, document_title: 'checkout-api.log (example)', latest_timestamp: '2024-06-01T10:41:00Z',
      line_number: 88, window_occurrences: 37, services: ['checkout-api'], analysed: true,
      reasons: ['matches the failing payment described'],
      relationship: { kind: 'inferred', basis: 'it names the database connection that the first message says ran out' },
    },
  ],
}
