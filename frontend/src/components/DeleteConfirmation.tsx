import { useState } from 'react'

import { ApiError, messageOf, type ApiClient } from '../api'
import type { Document } from '../types/Document'

type DeleteConfirmationProps = {
  client: ApiClient
  document: Document
  onCancel: () => void
  onDeleted: () => void
}

// Nothing is deleted until the second, clearly worded button is pressed.
function DeleteConfirmation({ client, document, onCancel, onDeleted }: DeleteConfirmationProps) {
  const [isDeleting, setIsDeleting] = useState(false)
  const [error, setError] = useState('')

  const contents =
    document.type === 'log'
      ? `its ${document.entry_count ?? 0} log entries`
      : `its file and ${document.chunk_count ?? 0} indexed chunks`

  async function remove() {
    setIsDeleting(true)
    setError('')

    try {
      await client.request(`/documents/${document.id}`, { method: 'DELETE' })
      onDeleted()
    } catch (failure) {
      // Already gone: someone else deleted it.
      if (failure instanceof ApiError && failure.status === 404) {
        onDeleted()
        return
      }
      setError(messageOf(failure))
      setIsDeleting(false)
    }
  }

  return (
    <div
      className="confirm-delete"
      role="alertdialog"
      aria-label={`Delete ${document.title}`}
      onKeyDown={(event) => event.key === 'Escape' && !isDeleting && onCancel()}
    >
      <p>
        Permanently delete <strong>{document.title}</strong> with {contents}? This cannot be undone.
      </p>
      <div className="confirm-actions">
        <button type="button" className="btn btn-sm" onClick={onCancel} disabled={isDeleting} autoFocus>
          Cancel
        </button>
        <button type="button" className="btn btn-sm btn-danger" onClick={remove} disabled={isDeleting}>
          {isDeleting ? 'Deleting...' : 'Delete permanently'}
        </button>
      </div>
      {error && <p className="error-message">{error}</p>}
    </div>
  )
}

export default DeleteConfirmation
