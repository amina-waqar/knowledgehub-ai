import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import App from '../App'
import { mockFetch } from '../test/mockFetch'

const OPEN = {
  registration: 'open',
  signup_available: true,
  invite_required: false,
  password_requirements: ['At least 10 characters (up to 128).'],
  username_requirements: '3 to 40 characters.',
}

afterEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  vi.unstubAllGlobals()
})

describe('sign in and create account are separate views', () => {
  it('offers account creation only when the server allows it', async () => {
    mockFetch((url) => (url.endsWith('/auth/config') ? { body: { ...OPEN, registration: 'closed', signup_available: false } } : undefined))
    render(<App />)

    expect(await screen.findByRole('button', { name: /Enter workspace/ })).toBeInTheDocument()
    expect(screen.queryByText('Create an account')).not.toBeInTheDocument()
  })

  it('shows a signup view with the requirements, and checks the form before sending anything', async () => {
    const fetchMock = mockFetch((url) => (url.endsWith('/auth/config') ? { body: OPEN } : undefined))
    render(<App />)

    await userEvent.click(await screen.findByText('Create an account'))
    expect(screen.getByText('At least 10 characters (up to 128).')).toBeInTheDocument()

    await userEvent.type(screen.getByLabelText('Choose a username'), 'ab')
    await userEvent.click(screen.getByRole('button', { name: 'Create account' }))

    expect(screen.getAllByRole('alert').length).toBeGreaterThan(0)
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/auth/signup'))).toBe(false)
  })

  it('asks for the invitation code only in invite mode', async () => {
    mockFetch((url) => (url.endsWith('/auth/config') ? { body: { ...OPEN, registration: 'invite', invite_required: true } } : undefined))
    render(<App />)

    await userEvent.click(await screen.findByText('Create an account'))

    expect(screen.getByLabelText('Invitation code')).toBeInTheDocument()
  })

  it('creates the account, signs in and never writes the password to storage', async () => {
    const calls: string[] = []
    mockFetch((url, init) => {
      calls.push(`${init?.method ?? 'GET'} ${url}`)
      if (url.endsWith('/auth/config')) return { body: OPEN }
      if (url.endsWith('/auth/signup')) return { status: 201, body: { id: 5 } }
      if (url.endsWith('/auth/login')) return { body: { access_token: 'tok', token_type: 'bearer' } }
      if (url.endsWith('/workspaces')) return { body: { workspaces: [{ id: 1, name: 'Mine', role: 'owner' }] } }
      if (url.endsWith('/me')) return { body: { id: 5, username: 'newperson', email: 'n@example.com', is_admin: false } }
      return { body: [] }
    })
    render(<App />)

    await userEvent.click(await screen.findByText('Create an account'))
    await userEvent.type(screen.getByLabelText('Choose a username'), 'newperson')
    await userEvent.type(screen.getByLabelText('Email address'), 'n@example.com')
    await userEvent.type(screen.getByLabelText('Choose a password'), 'a-long-secret-phrase')
    await userEvent.type(screen.getByLabelText('Repeat the password'), 'a-long-secret-phrase')
    await userEvent.click(screen.getByRole('button', { name: 'Create account' }))

    await waitFor(() => expect(localStorage.getItem('token')).toBe('tok'))
    expect(calls.some((c) => c.startsWith('POST') && c.endsWith('/auth/signup'))).toBe(true)
    const stored = JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage })
    expect(stored).not.toContain('a-long-secret-phrase')
  })

  it('returns to the sign-in screen, not the sign-up screen, when a new user logs out', async () => {
    // Found in the Milestone 2 acceptance run: the view chosen before signing up was kept after logout.
    mockFetch((url) => {
      if (url.endsWith('/auth/config')) return { body: OPEN }
      if (url.endsWith('/auth/signup')) return { status: 201, body: { id: 5 } }
      if (url.endsWith('/auth/login')) return { body: { access_token: 'tok', token_type: 'bearer' } }
      if (url.endsWith('/workspaces')) return { body: { workspaces: [{ id: 1, name: 'Mine', role: 'owner' }] } }
      if (url.endsWith('/me')) return { body: { id: 5, username: 'newperson', email: 'n@example.com', is_admin: false } }
      return { body: [] }
    })
    render(<App />)
    await userEvent.click(await screen.findByText('Create an account'))
    await userEvent.type(screen.getByLabelText('Choose a username'), 'newperson')
    await userEvent.type(screen.getByLabelText('Email address'), 'n@example.com')
    await userEvent.type(screen.getByLabelText('Choose a password'), 'a-long-secret-phrase')
    await userEvent.type(screen.getByLabelText('Repeat the password'), 'a-long-secret-phrase')
    await userEvent.click(screen.getByRole('button', { name: 'Create account' }))

    await userEvent.click(await screen.findByRole('button', { name: 'Log out' }))

    expect(await screen.findByRole('button', { name: /Enter workspace/ })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Get started' })).not.toBeInTheDocument()
  })

  it('shows and hides a password on request', async () => {
    mockFetch((url) => (url.endsWith('/auth/config') ? { body: OPEN } : undefined))
    render(<App />)

    const field = await screen.findByLabelText('Password')
    expect(field).toHaveAttribute('type', 'password')
    await userEvent.click(screen.getByRole('button', { name: 'Show' }))
    expect(field).toHaveAttribute('type', 'text')
  })
})

describe('a session that ends keeps the page', () => {
  it('asks to sign in again over the page and returns to the same place', async () => {
    localStorage.setItem('token', 'old')
    sessionStorage.setItem('loglens.destination', JSON.stringify({ page: 'documents' }))
    let fresh = false
    mockFetch((url) => {
      if (url.endsWith('/auth/login')) {
        fresh = true
        return { body: { access_token: 'new', token_type: 'bearer' } }
      }
      if (url.endsWith('/workspaces')) return fresh ? { body: { workspaces: [{ id: 1, name: 'W', role: 'owner' }] } } : { status: 401, body: { detail: 'expired' } }
      if (url.endsWith('/me')) return fresh ? { body: { id: 1, username: 'alice', email: 'a@example.com', is_admin: false } } : { status: 401, body: {} }
      return { body: [] }
    })
    render(<App />)

    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('Your session has ended')

    await userEvent.type(screen.getByLabelText('Username'), 'alice')
    await userEvent.type(screen.getByLabelText('Password'), 'pw-pw-pw-pw')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(JSON.parse(sessionStorage.getItem('loglens.destination') ?? '{}').page).toBe('documents')
    expect(JSON.stringify({ ...sessionStorage })).not.toContain('pw-pw-pw-pw')
  })

  it('fills in the user name from the expired token so only the password is needed', async () => {
    // Found in the Milestone 2 acceptance run: after a reload the dialog asked for the name again.
    const payload = btoa(JSON.stringify({ sub: 'alice' })).replace(/=+$/, '')
    localStorage.setItem('token', `header.${payload}.signature`)
    mockFetch((url) => {
      if (url.endsWith('/auth/config')) return { body: OPEN }
      if (url.endsWith('/workspaces') || url.endsWith('/me')) return { status: 401, body: { detail: 'expired' } }
      return { body: [] }
    })
    render(<App />)

    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('Your session has ended')
    expect(screen.getByLabelText('Username')).toHaveValue('alice')
  })
})
