import { API_URL } from '../api'

export type AuthConfig = {
  registration: 'closed' | 'invite' | 'open'
  signup_available: boolean
  invite_required: boolean
  password_requirements: string[]
  username_requirements: string
}

// Used when the server cannot be asked: sign-in only, nothing is offered that may not work.
export const CLOSED_CONFIG: AuthConfig = {
  registration: 'closed',
  signup_available: false,
  invite_required: false,
  password_requirements: [],
  username_requirements: '',
}

export async function fetchAuthConfig(): Promise<AuthConfig> {
  try {
    const response = await fetch(`${API_URL}/auth/config`)
    if (!response.ok) {
      return CLOSED_CONFIG
    }
    return (await response.json()) as AuthConfig
  } catch {
    return CLOSED_CONFIG
  }
}

export class AuthError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function detailOf(response: Response, fallback: string): Promise<string> {
  try {
    const body = await response.json()
    if (typeof body.detail === 'string') {
      return body.detail
    }
    if (Array.isArray(body.detail)) {
      return body.detail.map((d: { msg?: string }) => d.msg ?? '').filter(Boolean).join(' ') || fallback
    }
  } catch {
    // fall through
  }
  return fallback
}

export async function requestLogin(username: string, password: string): Promise<string> {
  let response: Response
  try {
    response = await fetch(`${API_URL}/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password }),
    })
  } catch {
    throw new AuthError(0, 'Could not reach the server. Check your connection and try again.')
  }
  if (response.status === 429) {
    throw new AuthError(429, await detailOf(response, 'Too many attempts. Wait a little and try again.'))
  }
  if (!response.ok) {
    throw new AuthError(response.status, 'Invalid username or password.')
  }
  const data = await response.json()
  return data.access_token as string
}

export type SignupInput = { username: string; email: string; password: string; inviteCode: string }

export async function requestSignup(input: SignupInput): Promise<void> {
  let response: Response
  try {
    response = await fetch(`${API_URL}/auth/signup`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        username: input.username.trim(),
        email: input.email.trim(),
        password: input.password,
        invite_code: input.inviteCode.trim() || null,
      }),
    })
  } catch {
    throw new AuthError(0, 'Could not reach the server. Check your connection and try again.')
  }
  if (!response.ok) {
    throw new AuthError(response.status, await detailOf(response, 'We could not create the account.'))
  }
}

// The user name a (possibly expired) access token was issued to. Reading it is not a check of the token;
// it only saves typing the name again when the session has ended.
export function usernameFromToken(token: string | null): string | null {
  try {
    const payload = token?.split('.')[1]
    if (!payload) return null
    const json = atob(payload.replace(/-/g, '+').replace(/_/g, '/'))
    const name = (JSON.parse(json) as { sub?: unknown }).sub
    return typeof name === 'string' && name ? name : null
  } catch {
    return null
  }
}
