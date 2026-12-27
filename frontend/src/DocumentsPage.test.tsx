import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import App from './App'
import { ACME, OTHER, signedInApi } from './test/fixtures'
import { method, type MockReply } from './test/mockFetch'

type Calls = { mock: { calls: unknown[][] } }

function count(fetchMock: Calls, verb: string, url: string) {
  return fetchMock.mock.calls.filter(
    ([to, init]) => String(to) === url && method(init as RequestInit) === verb
  ).length
}

async function openDocuments() {
  render(<App />)
  await userEvent.click(await screen.findByRole('button', { name: 'Documents' }))
}

async function fillUpload(name = 'a.log') {
  await userEvent.type(await screen.findByLabelText('Document title'), 'New log')
  await userEvent.upload(screen.getByLabelText('Choose file'), new File(['x'], name))
  await userEvent.click(screen.getByRole('button', { name: 'Upload Document' }))
}

describe('documents', () => {
  it('loads the list once and shows the metadata', async () => {
    const fetchMock = signedInApi(() => undefined)

    await openDocuments()

    expect(await screen.findByText('checkout.log')).toBeInTheDocument()
    expect(screen.getByText('120 entries')).toBeInTheDocument()
    expect(screen.getByText('Log')).toBeInTheDocument()
    expect(screen.getByText('Processed')).toBeInTheDocument()
    expect(screen.getByText('4.0 KB')).toBeInTheDocument()
    expect(count(fetchMock, 'GET', '/documents')).toBe(1)
  })

  it('says "1 chunk" and "1 entry" in the singular', async () => {
    signedInApi((url) =>
      url === '/documents'
        ? {
            body: {
              count: 2,
              can_manage: false,
              documents: [
                { id: 1, title: 'Guide', type: 'runbook', status: 'processed', uploaded_at: '2026-12-01T10:00:00Z', chunk_count: 1, entry_count: null, original_filename: 'g.md', size_bytes: 5 },
                { id: 2, title: 'Tiny log', type: 'log', status: 'processed', uploaded_at: '2026-12-01T10:00:00Z', chunk_count: null, entry_count: 1, original_filename: 't.log', size_bytes: 5 },
              ],
            },
          }
        : undefined
    )

    await openDocuments()

    expect(await screen.findByText('1 chunk')).toBeInTheDocument()
    expect(screen.getByText('1 entry')).toBeInTheDocument()
    expect(screen.getByText('2 documents')).toBeInTheDocument()
  })

  it('offers upload and delete only when the server allows it', async () => {
    signedInApi((url) =>
      url === '/documents'
        ? {
            body: {
              count: 0,
              documents: [{ id: 7, title: 'Read me', type: 'log', status: 'processed', uploaded_at: '2026-12-01T10:00:00Z' }],
              can_manage: false,
            },
          }
        : undefined
    )

    await openDocuments()

    expect(await screen.findByText('Read me')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Explore entries' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Delete/ })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Choose file')).not.toBeInTheDocument()
  })

  it('deletes only after an explicit confirmation', async () => {
    let gone = false
    const fetchMock = signedInApi((url, init): MockReply | undefined => {
      if (url === '/documents/7' && method(init) === 'DELETE') {
        gone = true
        return { status: 204 }
      }
      return gone && url === '/documents'
        ? { body: { count: 0, documents: [], can_manage: true } }
        : undefined
    })
    await openDocuments()

    await userEvent.click(await screen.findByRole('button', { name: 'Delete Checkout log' }))
    expect(screen.getByRole('alertdialog')).toHaveTextContent('its 120 log entries')
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(count(fetchMock, 'DELETE', '/documents/7')).toBe(0)

    await userEvent.click(screen.getByRole('button', { name: 'Delete Checkout log' }))
    await userEvent.click(screen.getByRole('button', { name: 'Delete permanently' }))

    expect(await screen.findByText('Checkout log was deleted.')).toBeInTheDocument()
    expect(await screen.findByText('No documents found.')).toBeInTheDocument()
    expect(count(fetchMock, 'DELETE', '/documents/7')).toBe(1)
  })

  it('keeps the document and says why when deletion is refused', async () => {
    signedInApi((url, init) =>
      url === '/documents/7' && method(init) === 'DELETE'
        ? { status: 409, body: { detail: 'This document is still being processed.', code: 'document_processing' } }
        : undefined
    )
    await openDocuments()

    await userEvent.click(await screen.findByRole('button', { name: 'Delete Checkout log' }))
    await userEvent.click(screen.getByRole('button', { name: 'Delete permanently' }))

    expect(await screen.findByText('This document is still being processed.')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Checkout log' })).toBeInTheDocument()
  })

  it.each([
    [413, { detail: 'The file is too large. The limit is 20 MB.', code: 'file_too_large' }, 'The file is too large. The limit is 20 MB.'],
    [503, { detail: 'The server is busy.', code: 'busy' }, 'The server is busy. Try again shortly.'],
    [422, { detail: 'The file is not text.', code: 'not_text' }, 'The file is not text.'],
  ])('shows the reason an upload was refused (%i)', async (status, body, message) => {
    signedInApi((url) => (url === '/admin/upload' ? { status, body } : undefined))
    await openDocuments()

    await fillUpload()

    expect(await screen.findByRole('alert')).toHaveTextContent(message)
    expect(screen.queryByText(/uploaded successfully/)).not.toBeInTheDocument()
  })

  it('links to the existing file when the upload is a duplicate', async () => {
    signedInApi((url) =>
      url === '/admin/upload'
        ? { status: 409, body: { detail: 'This file was already uploaded.', code: 'duplicate_file', existing_document_id: 7 } }
        : url.startsWith('/logs/7/entries')
          ? { body: { document_id: 7, limit: 50, offset: 0, count: 0, next_offset: null, entries: [], total: 0 } }
          : undefined
    )
    await openDocuments()
    await fillUpload()

    await userEvent.click(await screen.findByRole('button', { name: 'Open the existing file' }))

    expect(await screen.findByRole('heading', { level: 1, name: 'Checkout log' })).toBeInTheDocument()
  })

  it('says it does not know the outcome when the connection drops', async () => {
    signedInApi((url) => (url === '/admin/upload' ? Promise.reject(new TypeError('network')) : undefined))
    await openDocuments()

    await fillUpload()

    expect(await screen.findByRole('alert')).toHaveTextContent('may or may not have finished')
  })

  it('shows a waiting state without a percentage, then the ingestion result', async () => {
    let finish!: (reply: MockReply) => void
    signedInApi((url) =>
      url === '/admin/upload' ? new Promise<MockReply>((done) => (finish = done)) : undefined
    )
    await openDocuments()
    await fillUpload()

    expect(screen.getByRole('status')).toHaveTextContent('Uploading and processing a.log')
    expect(document.body.textContent).not.toContain('%')
    expect(screen.getByRole('button', { name: 'Uploading...' })).toBeDisabled()

    finish({
      status: 201,
      body: {
        id: 8, title: 'New log', type: 'log', status: 'processed',
        ingest_stats: { records: 4, physical_lines: 5, parse_status: { unparsed: 1 }, redactions_total: 2 },
      },
    })

    expect(await screen.findByText(/uploaded successfully/)).toHaveTextContent(
      '4 entries from 5 lines; 1 not recognised; 2 secrets masked.'
    )
  })

  it('asks to sign in again over the page when the token has expired, without discarding the page', async () => {
    signedInApi((url) => (url === '/documents' ? { status: 401, body: { detail: 'Could not validate credentials' } } : undefined))

    await openDocuments()

    expect(await screen.findByRole('dialog')).toHaveTextContent('Your session has ended')
    expect(screen.getByRole('navigation', { name: 'Main' })).toBeInTheDocument()
  })

  it('leaving without signing in returns to the sign-in screen and removes the token', async () => {
    signedInApi((url) => (url === '/documents' ? { status: 401, body: { detail: 'Could not validate credentials' } } : undefined))
    await openDocuments()

    await userEvent.click(await screen.findByRole('button', { name: 'Leave without signing in' }))

    expect(await screen.findByText(/Sign in to return to where you were/)).toBeInTheDocument()
    expect(localStorage.getItem('token')).toBeNull()
  })

  it('ends an expired session from the workspace page too', async () => {
    signedInApi((url) =>
      url === '/workspaces/1/members'
        ? { status: 401, body: { detail: 'Could not validate credentials' } }
        : undefined
    )
    render(<App />)
    await screen.findByRole('option', { name: 'Acme' })

    await userEvent.click(screen.getByRole('button', { name: 'Workspace' }))

    expect(await screen.findByRole('dialog')).toHaveTextContent('Your session has ended')
  })

  it('drops a workspace the user was removed from', async () => {
    let removed = false
    signedInApi(
      (url, _init, workspaceId) =>
        removed && url === '/analytics/summary' && workspaceId === '1'
          ? { status: 404, body: { detail: 'Workspace not found.' } }
          : url === '/analytics/summary'
            ? { status: 500, body: {} }
            : undefined,
      () => (removed ? [OTHER] : [ACME, OTHER])
    )
    await openDocuments()
    await screen.findByText('checkout.log')

    removed = true
    await userEvent.click(screen.getByRole('button', { name: 'Analytics' }))

    await waitFor(() => expect(localStorage.getItem('workspaceId')).toBe('2'))
    expect(screen.queryByRole('option', { name: 'Acme' })).not.toBeInTheDocument()
    expect(screen.queryByText('checkout.log')).not.toBeInTheDocument()
  })
})
