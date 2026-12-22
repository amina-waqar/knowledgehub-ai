import { useCallback, useEffect, useMemo, useState } from 'react'
import './App.css'

import LoginForm from './components/LoginForm'
import WorkspaceMembers from './components/WorkspaceMembers'
import WorkspaceSelector from './components/WorkspaceSelector'
import { API_URL, authHeaders, createClient, errorMessage, singleFlight } from './api'
import AnalyticsPage from './pages/AnalyticsPage'
import DocumentsPage from './pages/DocumentsPage'
import IncidentsPage from './pages/IncidentsPage'
import { hasRole } from './workspaceRoles'

import type { User } from './types/User'
import type { Workspace, WorkspaceListResponse } from './types/Workspace'

type Page = 'incidents' | 'documents' | 'analytics' | 'workspace'

function App() {
  const [token, setToken] = useState<string | null>(
    localStorage.getItem('token')
  )

  const [user, setUser] = useState<User | null>(null)

  const [loginError, setLoginError] = useState('')
  const [isLoggingIn, setIsLoggingIn] = useState(false)

  const [currentPage, setCurrentPage] = useState<Page>('incidents')
  // The open log file, remembered with its workspace so it cannot follow a switch.
  const [openLog, setOpenLog] = useState<{ id: number; workspaceId: number } | null>(null)

  const [workspaces, setWorkspaces] = useState<Workspace[]>([])
  const [workspaceId, setWorkspaceId] = useState<number | null>(null)
  const [workspacesError, setWorkspacesError] = useState('')

  const currentWorkspace =
    workspaces.find((workspace) => workspace.id === workspaceId) ?? null
  const canEdit = hasRole(currentWorkspace?.role, 'member')

  function login(username: string, password: string) {
    setIsLoggingIn(true)
    setLoginError('')

    fetch(`${API_URL}/auth/login`, { //send http request to backend
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        username,
        password,
      }),
    })
      .then((response) => {
        if (!response.ok) {
          throw new Error('Invalid username or password')
        }

        return response.json()
      })
      .then((data) => {
        localStorage.setItem('token', data.access_token)
        setToken(data.access_token)
      })
      .catch((error) => {
        setLoginError(error.message)
      })
      .finally(() => {
        setIsLoggingIn(false)
      })
  }

  const logout = useCallback(() => {
    localStorage.removeItem('token')
    localStorage.removeItem('workspaceId')
    setToken(null)
    setUser(null)

    setWorkspaces([])
    setWorkspaceId(null)
    setWorkspacesError('')

    setOpenLog(null)
    setCurrentPage('incidents')
  }, [])

  const expireSession = useCallback(
    (refused: string) => {
      // A late answer for a previous sign-in must not end the current one.
      if (localStorage.getItem('token') === refused) {
        logout()
        setLoginError('Your session has expired. Please sign in again.')
      }
    },
    [logout]
  )

  const loadWorkspaces = useCallback(
    (preferredId: number | null) => {
      if (!token) {
        return Promise.resolve()
      }

      return fetch(`${API_URL}/workspaces`, {
        headers: authHeaders(token, null),
      })
        .then((response) => {
          if (response.status === 401) {
            expireSession(token)
          }
          if (!response.ok) {
            throw new Error('Could not load workspaces')
          }

          return response.json()
        })
        .then((data: WorkspaceListResponse) => {
          if (localStorage.getItem('token') !== token) {
            return
          }
          const savedId =
            preferredId ?? Number(localStorage.getItem('workspaceId'))
          const chosen =
            data.workspaces.find((workspace) => workspace.id === savedId) ??
            data.workspaces[0] ??
            null

          setWorkspaces(data.workspaces)
          setWorkspaceId(chosen ? chosen.id : null)
          setWorkspacesError('')

          if (chosen) {
            localStorage.setItem('workspaceId', String(chosen.id))
          }
        })
        .catch((error) => {
          setWorkspacesError(error.message)
        })
    },
    [token, expireSession]
  )

  // Several requests can be refused at once; one reload answers them all.
  const refreshAccess = useMemo(
    () => singleFlight(() => loadWorkspaces(null)),
    [loadWorkspaces]
  )

  const handleRefused = useCallback(
    (status: number) => {
      if (status === 401 && token) {
        expireSession(token)
      } else if (status === 403 || status === 404) {
        refreshAccess()
      }
    },
    [token, expireSession, refreshAccess]
  )

  // Bound to one workspace: pages get a new client, and are remounted, when
  // the workspace changes, which discards everything they held.
  const client = useMemo(
    () =>
      token
        ? createClient({
            token,
            workspaceId,
            onUnauthorized: expireSession,
            onAccessChanged: refreshAccess,
          })
        : null,
    [token, workspaceId, expireSession, refreshAccess]
  )

  useEffect(() => {
    loadWorkspaces(null)
  }, [loadWorkspaces])

  function selectWorkspace(id: number) {
    setWorkspaceId(id)
    localStorage.setItem('workspaceId', String(id))
    setOpenLog(null)
  }

  function goToPage(page: Page) {
    setCurrentPage(page)
    setOpenLog(null)
  }

  function showLog(documentId: number | null) {
    setOpenLog(
      documentId === null || workspaceId === null ? null : { id: documentId, workspaceId }
    )
    setCurrentPage('documents')
  }

  async function createWorkspace(name: string) {
    if (!token) {
      return
    }

    const response = await fetch(`${API_URL}/workspaces`, {
      method: 'POST',
      headers: {
        ...authHeaders(token, null),
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ name }),
    })

    if (!response.ok) {
      handleRefused(response.status)
      throw new Error(await errorMessage(response, 'Could not create workspace'))
    }

    const created: Workspace = await response.json()
    await loadWorkspaces(created.id)
    selectWorkspace(created.id)
  }

  useEffect(() => {
    if (!token) {
      return
    }

    fetch(`${API_URL}/me`, {
      headers: authHeaders(token, null),
    })
      .then((response) => {
        if (response.status === 401) {
          expireSession(token)
        }
        return response.ok ? response.json() : null
      })
      .then((data: User | null) => {
        if (data && localStorage.getItem('token') === token) {
          setUser(data)
        }
      })
      // Offline or a server fault: stay signed in; the pages show their own errors.
      .catch(() => {})
  }, [token, expireSession])

  if (!token || !client) {
    return (
      <LoginForm
        onLogin={login}
        error={loginError}
        isLoggingIn={isLoggingIn}
      />
    )
  }

  const pages: { id: Page; label: string }[] = [
    { id: 'incidents', label: 'Incidents' },
    { id: 'documents', label: 'Documents' },
    { id: 'analytics', label: 'Analytics' },
    { id: 'workspace', label: 'Workspace' },
  ]

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="sidebar-brand">
          <span className="brand-mark" aria-hidden="true">
            <span />
            <span />
          </span>
          LogLens AI
        </div>

        <WorkspaceSelector
          workspaces={workspaces}
          currentWorkspaceId={workspaceId}
          onSelect={selectWorkspace}
          onCreate={createWorkspace}
        />

        {workspacesError && <p className="workspace-error">{workspacesError}</p>}

        <nav aria-label="Main">
          {pages.map((page) => (
            <button
              key={page.id}
              type="button"
              className={currentPage === page.id ? 'nav-button active' : 'nav-button'}
              aria-current={currentPage === page.id ? 'page' : undefined}
              onClick={() => goToPage(page.id)}
            >
              {page.label}
            </button>
          ))}
        </nav>

        <div className="sidebar-bottom">
          {user && <p className="signed-in-user">Signed in as {user.username}</p>}

          <button type="button" className="logout-button" onClick={logout}>
            Log out
          </button>
        </div>
      </aside>

      <main className="main-content">
        {/* Keyed by workspace: switching throws away the old workspace's screens. */}
        {workspaceId !== null && currentPage !== 'workspace' && (
          <div key={workspaceId}>
            {currentPage === 'incidents' && <IncidentsPage client={client} canEdit={canEdit} />}
            {currentPage === 'documents' && (
              <DocumentsPage
                client={client}
                openLogId={openLog?.workspaceId === workspaceId ? openLog.id : null}
                onOpenLog={showLog}
              />
            )}
            {currentPage === 'analytics' && <AnalyticsPage client={client} />}
          </div>
        )}

        {currentPage === 'workspace' && (
          <div className="page">
            <header className="page-header">
              <h1>Workspace</h1>
              {currentWorkspace && (
                <p className="page-subtitle">
                  Incidents, documents and AI answers in <strong>{currentWorkspace.name}</strong> are
                  only visible to its members.
                </p>
              )}
            </header>

            {currentWorkspace ? (
              <WorkspaceMembers
                key={currentWorkspace.id}
                token={token}
                workspace={currentWorkspace}
                currentUserId={user?.id ?? null}
                onRefused={handleRefused}
              />
            ) : (
              <p className="state">No workspace selected.</p>
            )}
          </div>
        )}
      </main>
    </div>
  )
}

export default App