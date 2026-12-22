import { useRef, useState } from 'react'

import { ApiError, messageOf, type ApiClient } from '../api'
import { useElapsedSeconds } from '../hooks/useElapsedSeconds'
import type { UploadResult } from '../types/Log'

type UploadFormProps = {
  client: ApiClient
  onUploaded: () => void
  onOpenLog: (documentId: number) => void
}

type Failure = { message: string; existingId: number | null }

function Processing({ filename }: { filename: string }) {
  const seconds = useElapsedSeconds()

  return (
    <div className="waiting" role="status">
      <span className="spinner" aria-hidden="true" />
      <p>
        Uploading and processing {filename} ({seconds}s). The server checks, parses and stores the
        file before it answers.
      </p>
    </div>
  )
}

function describe(error: unknown): Failure {
  if (!(error instanceof ApiError)) {
    return { message: messageOf(error), existingId: null }
  }
  if (error.status === 0) {
    return {
      message:
        'The connection was lost. The upload may or may not have finished: check the list before trying again.',
      existingId: null,
    }
  }
  const existing = error.body.existing_document_id
  return {
    message: error.code === 'busy' ? `${error.message} Try again shortly.` : error.message,
    existingId: typeof existing === 'number' ? existing : null,
  }
}

function UploadForm({ client, onUploaded, onOpenLog }: UploadFormProps) {
  const [title, setTitle] = useState('')
  const [service, setService] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [isUploading, setIsUploading] = useState(false)
  const [failure, setFailure] = useState<Failure | null>(null)
  const [uploaded, setUploaded] = useState<UploadResult | null>(null)
  const fileInput = useRef<HTMLInputElement>(null)

  const isLog = /\.(log|jsonl|ndjson)$/i.test(file?.name ?? '')

  async function upload(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()

    if (isUploading || !file || !title.trim()) {
      return
    }

    setIsUploading(true)
    setFailure(null)
    setUploaded(null)

    const form = new FormData()
    form.append('title', title)
    form.append('file', file)
    if (isLog && service.trim()) {
      form.append('service', service.trim())
    }

    try {
      const result = await client.request<UploadResult>('/admin/upload', {
        method: 'POST',
        body: form,
      })
      setUploaded(result)
      setTitle('')
      setService('')
      setFile(null)
      if (fileInput.current) {
        fileInput.current.value = ''
      }
      onUploaded()
    } catch (error) {
      setFailure(describe(error))
    } finally {
      setIsUploading(false)
    }
  }

  const stats = uploaded?.ingest_stats

  return (
    <form className="panel upload-panel" onSubmit={upload}>
      <div>
        <h2>Upload a file</h2>
        <p className="section-note">
          Logs (.log, .jsonl, .ndjson) are parsed into searchable entries. Runbooks (.pdf, .txt,
          .md) are split and indexed for retrieval. The server sets the size limit and states it if
          a file is refused.
        </p>
      </div>

      <div className="upload-grid">
        <div className="field">
          <label htmlFor="document-title">Document title</label>
          <input
            id="document-title"
            className="input"
            type="text"
            maxLength={200}
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            placeholder="Example: API Timeout Runbook"
          />
        </div>

        <div className="field">
          <label htmlFor="document-file">Choose file</label>
          <input
            id="document-file"
            className="file-input"
            ref={fileInput}
            type="file"
            accept=".log,.jsonl,.ndjson,.pdf,.txt,.md"
            onChange={(event) => setFile(event.target.files?.[0] ?? null)}
          />
        </div>

        {isLog && (
          <div className="field span-all">
            <label htmlFor="document-service">Service name (optional)</label>
            <input
              id="document-service"
              className="input"
              type="text"
              maxLength={100}
              value={service}
              onChange={(event) => setService(event.target.value)}
              placeholder="Used for lines that name no service"
            />
          </div>
        )}
      </div>

      <div className="upload-actions">
        <button
          type="submit"
          className="btn btn-primary"
          disabled={isUploading || !title.trim() || !file}
        >
          {isUploading ? 'Uploading...' : 'Upload Document'}
        </button>
      </div>

      {isUploading && file && <Processing filename={file.name} />}

      {failure && (
        <p className="error-message" role="alert">
          {failure.message}
          {failure.existingId !== null && isLog && (
            <button type="button" className="btn btn-sm" onClick={() => onOpenLog(failure.existingId!)}>
              Open the existing file
            </button>
          )}
        </p>
      )}

      {uploaded && (
        <p className="success-message" role="status">
          {uploaded.title} uploaded successfully.{' '}
          {stats &&
            `${stats.records} entries from ${stats.physical_lines} lines; ${stats.parse_status.unparsed ?? 0} not recognised; ${stats.redactions_total} secrets masked. `}
          {uploaded.chunk_count !== undefined && `${uploaded.chunk_count} chunks indexed. `}
          {uploaded.type === 'log' && (
            <button type="button" className="btn btn-sm" onClick={() => onOpenLog(uploaded.id)}>
              Explore entries
            </button>
          )}
        </p>
      )}
    </form>
  )
}

export default UploadForm
