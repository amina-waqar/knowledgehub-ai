import { useCallback, useRef, useState } from 'react'

import type { ApiClient } from '../api'
import Breadcrumb, { type Crumb } from '../components/Breadcrumb'
import LogEntryTable from '../components/LogEntryTable'
import LogFilterBar from '../components/LogFilterBar'
import LogSummaryPanel from '../components/LogSummaryPanel'
import RecurringProblems from '../components/RecurringProblems'
import Timestamp from '../components/Timestamp'
import { capitalise, formatBytes, formatCount, formatUtc } from '../format'
import { useApiData } from '../hooks/useApiData'
import { entriesPath, NO_FILTERS } from '../logQuery'
import type { LogEntriesResponse, LogSummary } from '../types/Log'

type LogExplorerProps = {
  client: ApiClient
  documentId: number
  // Where the user came from, nearest last: the breadcrumb leads back up it.
  trail: Crumb[]
  // Shown until the summary arrives; the file's own title replaces it.
  fallbackTitle?: string
}

function LogExplorer({ client, documentId, trail, fallbackTitle }: LogExplorerProps) {
  // Filters and position change together, so a new filter never requests an
  // old page first. `offsets` is the trail of next_offset values followed.
  const [query, setQuery] = useState({ filters: NO_FILTERS, offsets: [0], total: null as number | null })
  // What a chosen recurring message looks like, for the filter indicator.
  const [templateLabel, setTemplateLabel] = useState('')
  const entriesHeading = useRef<HTMLHeadingElement | null>(null)
  const { filters, offsets } = query
  const offset = offsets[offsets.length - 1]

  const badRange = filters.start !== '' && filters.end !== '' && filters.start > filters.end

  // The summary also carries the file's own details, so this page looks the
  // same whichever way it was opened, with no second request.
  const summary = useApiData<LogSummary>(client, `/logs/${documentId}/summary`)
  const page = useApiData<LogEntriesResponse>(
    client,
    badRange ? null : entriesPath(documentId, filters, offset)
  )

  const changeFilters = useCallback((changes: Partial<typeof NO_FILTERS>) => {
    setQuery((current) => ({
      filters: { ...current.filters, ...changes },
      offsets: [0],
      total: null,
    }))
  }, [])

  // While the next page loads, the last one stays up, dimmed.
  const shown = page.data ?? (page.error || badRange ? undefined : page.previous)
  const total = page.data?.total ?? query.total

  function nextPage() {
    const next = page.data?.next_offset
    if (next != null) {
      setQuery((current) => ({ ...current, offsets: [...current.offsets, next], total }))
    }
  }

  function previousPage() {
    setQuery((current) => ({ ...current, offsets: current.offsets.slice(0, -1) }))
  }

  const file = summary.data?.document
  const title = file?.title ?? fallbackTitle ?? 'Log file'

  return (
    <div className="page">
      <header className="page-header">
        <Breadcrumb trail={[...trail, { label: title }]} />
        <h1>{title}</h1>

        {file && summary.data && (
          <>
            <div className="page-meta">
              <span>{file.original_filename ?? '—'}</span>
              <span>{formatBytes(file.size_bytes)}</span>
              <span>
                Uploaded <Timestamp value={file.uploaded_at} />
              </span>
              <span className="badge badge-ok">{capitalise(file.status)}</span>
            </div>
            <div className="page-meta">
              <span>{formatCount(summary.data.total_log_entries, 'entry', 'entries')}</span>
              {summary.data.first_log_entry_at && (
                <span>
                  Entries from {formatUtc(summary.data.first_log_entry_at)} to{' '}
                  {formatUtc(summary.data.last_log_entry_at)}
                </span>
              )}
            </div>
          </>
        )}
      </header>

      {summary.error ? (
        <p className="error-message">
          {summary.error}{' '}
          <button type="button" className="btn btn-sm" onClick={summary.reload}>
            Try again
          </button>
        </p>
      ) : summary.data ? (
        <>
          <LogSummaryPanel summary={summary.data} />
          <RecurringProblems
            client={client}
            documentId={documentId}
            activeTemplate={filters.template}
            onSelect={(template, pattern) => {
              setTemplateLabel(pattern)
              changeFilters({ template })
              if (template) {
                // The table is far below the list: bring it into view and tell screen readers.
                const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
                entriesHeading.current?.scrollIntoView?.({ behavior: reduced ? 'auto' : 'smooth', block: 'start' })
                entriesHeading.current?.focus({ preventScroll: true })
              }
            }}
          />
        </>
      ) : (
        <p className="state" role="status">
          Loading summary...
        </p>
      )}

      <section className="section" aria-label="Log entries">
        <div className="section-header">
          <h2 ref={entriesHeading} tabIndex={-1}>
            Log entries
          </h2>
          {total !== null && (
            <span className="section-note">{formatCount(total, 'matching entry', 'matching entries')}</span>
          )}
        </div>

        <LogFilterBar
          filters={filters}
          services={Object.keys(summary.data?.services ?? {})}
          onChange={changeFilters}
        />

        {filters.template && (
          <p className="filter-chip" role="status">
            Filtered to one message group{templateLabel ? `: ${templateLabel}` : ''}
            {total !== null && ` (${formatCount(total, 'entry', 'entries')})`}.
            <button type="button" className="btn btn-sm" onClick={() => changeFilters({ template: '' })}>
              Show all entries
            </button>
          </p>
        )}

        {badRange && (
          <p className="error-message" role="alert">
            “From” must not be later than “To”.
          </p>
        )}
        {page.error && (
          <p className="error-message" role="alert">
            {page.error}{' '}
            <button type="button" className="btn btn-sm" onClick={page.reload}>
              Try again
            </button>
          </p>
        )}

        {page.data?.count === 0 ? (
          <p className="state" role="status">
            No entries match these filters.
          </p>
        ) : shown ? (
          <div className={page.isLoading ? 'table-card stale' : 'table-card'} aria-busy={page.isLoading}>
            <LogEntryTable entries={shown.entries} />
            <div className="table-footer">
              <span role="status">
                {page.isLoading || !page.data
                  ? 'Loading entries...'
                  : `Showing ${offset + 1}–${offset + page.data.count}${total === null ? '' : ` of ${total.toLocaleString()}`} entries`}
              </span>
              <div className="pager">
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={previousPage}
                  disabled={offsets.length === 1 || page.isLoading}
                >
                  Previous
                </button>
                <span>Page {offsets.length}</span>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={nextPage}
                  disabled={page.data?.next_offset == null}
                >
                  Next
                </button>
              </div>
            </div>
          </div>
        ) : (
          !page.error &&
          !badRange && (
            <p className="state" role="status">
              Loading entries...
            </p>
          )
        )}
      </section>
    </div>
  )
}

export default LogExplorer
