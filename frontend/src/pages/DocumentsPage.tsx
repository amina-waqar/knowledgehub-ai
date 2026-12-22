import { useState } from 'react'

import type { ApiClient } from '../api'
import DeleteConfirmation from '../components/DeleteConfirmation'
import Timestamp from '../components/Timestamp'
import UploadForm from '../components/UploadForm'
import { capitalise, formatBytes, formatCount } from '../format'
import { useApiData } from '../hooks/useApiData'
import type { DocumentListResponse } from '../types/Document'
import LogExplorer from './LogExplorer'

type DocumentsPageProps = {
  client: ApiClient
  openLogId: number | null
  onOpenLog: (documentId: number | null) => void
}

const STATUS_TONE: Record<string, string> = {
  processed: 'badge-ok',
  processing: 'badge-warning',
  failed: 'badge-danger',
}

function DocumentsPage({ client, openLogId, onOpenLog }: DocumentsPageProps) {
  const list = useApiData<DocumentListResponse>(client, '/documents')
  const [deletingId, setDeletingId] = useState<number | null>(null)
  const [notice, setNotice] = useState('')

  const response = list.data ?? list.previous
  const documents = response?.documents ?? []
  const canManage = response?.can_manage ?? false

  if (openLogId !== null) {
    return (
      <LogExplorer
        key={openLogId}
        client={client}
        documentId={openLogId}
        trail={[{ label: 'Documents', title: 'Back to documents', onSelect: () => onOpenLog(null) }]}
        fallbackTitle={documents.find((item) => item.id === openLogId)?.title}
      />
    )
  }

  return (
    <div className="page">
      <header className="page-header">
        <h1>Documents</h1>
        <p className="page-subtitle">Runbooks and log files available to investigations in this workspace.</p>
      </header>

      {response &&
        (canManage ? (
          <UploadForm client={client} onUploaded={list.reload} onOpenLog={onOpenLog} />
        ) : (
          <p className="workspace-note">
            Uploading and deleting documents needs the admin or owner role in this workspace.
          </p>
        ))}

      <section className="section" aria-label="Knowledge base">
        <div className="section-header">
          <h2>Knowledge base</h2>
          {documents.length > 0 && <span className="section-note">{formatCount(documents.length, 'document')}</span>}
        </div>

        {notice && (
          <p className="success-message" role="status">
            {notice}
          </p>
        )}

        {list.error ? (
          <p className="error-message">
            {list.error}{' '}
            <button type="button" className="btn btn-sm" onClick={list.reload}>
              Try again
            </button>
          </p>
        ) : list.isLoading && !response ? (
          <p className="state" role="status">
            Loading documents...
          </p>
        ) : documents.length === 0 ? (
          <p className="state">No documents found.</p>
        ) : (
          <ul className="doc-list">
            {documents.map((item) => (
              <li key={item.id} className="doc-row">
                <div className="doc-title">
                  <h3>{item.title}</h3>
                  <span className="badge">{item.type === 'log' ? 'Log' : item.type === 'runbook' ? 'Runbook' : capitalise(item.type)}</span>
                  <span className={`badge ${STATUS_TONE[item.status] ?? ''}`}>{capitalise(item.status)}</span>
                </div>

                <div className="doc-meta">
                  <span>
                    {item.type === 'log'
                      ? item.entry_count == null ? 'Entries: N/A' : formatCount(item.entry_count, 'entry', 'entries')
                      : item.chunk_count == null ? 'Chunks: N/A' : formatCount(item.chunk_count, 'chunk')}
                  </span>
                  <span>{item.original_filename ?? '—'}</span>
                  <span>{formatBytes(item.size_bytes)}</span>
                  <span>
                    Uploaded <Timestamp value={item.uploaded_at} />
                  </span>
                </div>

                {deletingId === item.id ? (
                  <DeleteConfirmation
                    client={client}
                    document={item}
                    onCancel={() => setDeletingId(null)}
                    onDeleted={() => {
                      setDeletingId(null)
                      setNotice(`${item.title} was deleted.`)
                      list.reload()
                    }}
                  />
                ) : (
                  <div className="doc-actions">
                    {item.type === 'log' && (
                      <button type="button" className="btn btn-sm" onClick={() => onOpenLog(item.id)}>
                        Explore entries
                      </button>
                    )}
                    {canManage && (
                      <button
                        type="button"
                        className="btn btn-sm btn-danger-outline"
                        aria-label={`Delete ${item.title}`}
                        onClick={() => {
                          setNotice('')
                          setDeletingId(item.id)
                        }}
                      >
                        Delete
                      </button>
                    )}
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}

export default DocumentsPage
