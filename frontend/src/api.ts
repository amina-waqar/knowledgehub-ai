export const API_URL = import.meta.env.VITE_API_URL || ''

export function authHeaders(
  token: string,
  workspaceId: number | null
): Record<string, string> {
  const headers: Record<string, string> = {
    Authorization: `Bearer ${token}`,
  }

  if (workspaceId !== null) {
    headers['X-Workspace-Id'] = String(workspaceId)
  }

  return headers
}

export async function errorMessage(
  response: Response,
  fallback: string
): Promise<string> {
  try {
    const body = await response.json()
    return typeof body.detail === 'string' ? body.detail : fallback
  } catch {
    return fallback
  }
}

export class ApiError extends Error {
  status: number
  code: string | null
  body: Record<string, unknown>

  constructor(status: number, message: string, body: Record<string, unknown> = {}) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = typeof body.code === 'string' ? body.code : null
    this.body = body
  }
}

export type ApiClient = {
  request: <T>(path: string, init?: RequestInit) => Promise<T>
}

type ClientOptions = {
  token: string
  workspaceId: number | null
  // The token was refused: it expired or the account is gone.
  onUnauthorized: (token: string) => void
  // The server refused something this screen thought was allowed, so the
  // membership or role may have changed.
  onAccessChanged: () => void
}

// Every request made through one client carries the same token and workspace,
// whatever is selected by the time the answer arrives.
export function createClient({
  token,
  workspaceId,
  onUnauthorized,
  onAccessChanged,
}: ClientOptions): ApiClient {
  return {
    async request<T>(path: string, init: RequestInit = {}): Promise<T> {
      let response: Response
      try {
        response = await fetch(`${API_URL}${path}`, {
          ...init,
          headers: {
            ...authHeaders(token, workspaceId),
            ...(init.headers as Record<string, string> | undefined),
          },
        })
      } catch (error) {
        if (init.signal?.aborted) {
          throw error
        }
        throw new ApiError(0, 'Could not reach the server.')
      }

      if (response.ok) {
        return (response.status === 204 ? undefined : await response.json()) as T
      }

      const body = await response.json().catch(() => ({}))
      const detail = typeof body?.detail === 'string' ? body.detail : ''

      if (response.status === 401) {
        onUnauthorized(token)
      } else if (
        response.status === 403 ||
        (response.status === 404 && detail === 'Workspace not found.')
      ) {
        onAccessChanged()
      }

      throw new ApiError(
        response.status,
        detail || `The request failed (${response.status}).`,
        body ?? {}
      )
    },
  }
}

export function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : 'Something went wrong.'
}

// Calls made while one is still running are answered by that one.
export function singleFlight(run: () => Promise<unknown>): () => void {
  let running = false
  return () => {
    if (!running) {
      running = true
      run().finally(() => {
        running = false
      })
    }
  }
}
