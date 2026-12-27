import { useState } from 'react'

import { messageOf, type ApiClient } from '../api'
import { formatUtc } from '../format'
import { useApiData } from '../hooks/useApiData'

type Invitation = {
  id: number
  note: string | null
  status: string
  created_at: string
  expires_at: string
}

// For global administrators only (the server enforces it). A code is shown once, when it is made.
function InvitationsPanel({ client }: { client: ApiClient }) {
  const list = useApiData<{ invitations: Invitation[] }>(client, '/admin/invitations')
  const [note, setNote] = useState('')
  const [hours, setHours] = useState('72')
  const [code, setCode] = useState('')
  const [error, setError] = useState('')
  const [working, setWorking] = useState(false)

  async function create() {
    setWorking(true)
    setError('')
    try {
      const made = await client.request<{ code: string }>('/admin/invitations', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ note: note.trim() || null, expires_in_hours: Number(hours) || null }),
      })
      setCode(made.code)
      setNote('')
      list.reload()
    } catch (problem) {
      setError(messageOf(problem))
    } finally {
      setWorking(false)
    }
  }

  async function revoke(id: number) {
    try {
      await client.request(`/admin/invitations/${id}`, { method: 'DELETE' })
      list.reload()
    } catch (problem) {
      setError(messageOf(problem))
    }
  }

  return (
    <section className="panel" aria-label="Invitations">
      <h2>Invitations</h2>
      <p className="section-note">
        Each code works once and expires. The code is shown only now; copy it and send it to the person yourself.
      </p>

      <div className="incident-form-row">
        <div className="field">
          <label htmlFor="invite-note">Who is it for? (optional)</label>
          <input id="invite-note" className="input" value={note} onChange={(event) => setNote(event.target.value)} maxLength={200} />
        </div>
        <div className="field">
          <label htmlFor="invite-hours">Valid for (hours)</label>
          <input id="invite-hours" className="input" type="number" min={1} value={hours} onChange={(event) => setHours(event.target.value)} />
        </div>
      </div>
      <div className="form-actions">
        <button type="button" className="btn btn-primary" disabled={working} onClick={() => void create()}>
          {working ? 'Creating...' : 'Create invitation'}
        </button>
      </div>

      {code && (
        <p className="notice" role="status">
          New invitation code (shown once): <code>{code}</code>
        </p>
      )}
      {error && <p className="error-message">{error}</p>}

      {list.data && list.data.invitations.length > 0 && (
        <ul className="plain-list">
          {list.data.invitations.map((invitation) => (
            <li key={invitation.id}>
              {invitation.note || `Invitation ${invitation.id}`} · {invitation.status} · expires {formatUtc(invitation.expires_at)}{' '}
              {invitation.status === 'active' && (
                <button type="button" className="btn btn-sm" onClick={() => void revoke(invitation.id)}>
                  Revoke
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

export default InvitationsPanel
