import { useCallback, useEffect, useMemo, useState } from 'react'
import './App.css'

import LoginForm from './components/LoginForm'
import SignupForm from './components/SignupForm'
import ReauthDialog from './auth/ReauthDialog'
import { CLOSED_CONFIG, AuthError, fetchAuthConfig, requestLogin, requestSignup, usernameFromToken } from './auth/authApi'
import type { AuthConfig, SignupInput } from './auth/authApi'
import InvitationsPanel from './components/InvitationsPanel'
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

const PAGES: Page[] = ['incidents', 'documents', 'analytics', 'workspace']
const DESTINATION_KEY = 'loglens.destination'

// Only where the person was (a page name), never anything they typed or a credential.
// sessionStorage is cleared when the tab closes.
function savedPage(): Page {
  try {
    const saved = JSON.parse(sessionStorage.getItem(DESTINATION_KEY) ?? 'null')
    return PAGES.includes(saved?.page) ? saved.page : 'incidents'
  } catch {
    return 'incidents'
  }
}

function App() {
  const [token, setToken] = useState<string | null>(
    localStorage.getItem('token')
  )

  const [user, setUser] = useState<User | null>(null)

  const [loginError, setLoginError] = useState('')
  const [isLoggingIn, setIsLoggingIn] = useState(false)

  const [authConfig, setAuthConfig] = useState<AuthConfig>(CLOSED_CONFIG)
  const [authView, setAuthView] = useState<'login' | 'signup'>('login')
  const [signupError, setSignupError] = useState('')
  const [isSigningUp, setIsSigningUp] = useState(false)
  const [signedOutNotice, setSignedOutNotice] = useState('')
  // The session ended while the person was working: the page stays, a dialog asks them to sign in again.
  const [sessionEnded, setSessionEnded] = useState(false)
  const [reauthError, setReauthError] = useState('')
  const [isReauthing, setIsReauthing] = useState(false)

  const [currentPage, setCurrentPage] = useState<Page>(savedPage)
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

    requestLogin(username, password)
      .then((accessToken) => {
        localStorage.setItem('token', accessToken)
        setToken(accessToken)
        setSignedOutNotice('')
      })
      .catch((error: Error) => {
        setLoginError(error.message)
      })
      .finally(() => {
        setIsLoggingIn(false)
      })
  }

  async function signup(input: SignupInput) {
    setIsSigningUp(true)
    setSignupError('')
    try {
      await requestSignup(input)
    } catch (error) {
      setSignupError(error instanceof Error ? error.message : 'We could not create the account.')
      setIsSigningUp(false)
      return
    }
    // The account exists; sign in with the same details, held only in memory.
    try {
      const accessToken = await requestLogin(input.username.trim(), input.password)
      localStorage.setItem('token', accessToken)
      setToken(accessToken)
    } catch (error) {
      setAuthView('login')
      setLoginError(
        error instanceof AuthError && error.status === 429
          ? error.message
          : 'Your account was created. Sign in to continue.'
      )
    } finally {
      setIsSigningUp(false)
    }
  }

  async function reauthenticate(username: string, password: string) {
    if (user && user.username.toLowerCase() !== username.trim().toLowerCase()) {
      setReauthError(`Sign in as ${user.username} to keep your work, or leave without signing in.`)
      return
    }
    setIsReauthing(true)
    setReauthError('')
    try {
      const accessToken = await requestLogin(username, password)
      localStorage.setItem('token', accessToken)
      // Pages stay mounted: they receive the new token through a new client.
      setToken(accessToken)
      setSessionEnded(false)
    } catch (error) {
      setReauthError(error instanceof Error ? error.message : 'Could not sign in.')
    } finally {
      setIsReauthing(false)
    }
  }

  const logout = useCallback((keepDestination = false) => {
    localStorage.removeItem('token')
    localStorage.removeItem('workspaceId')
    if (!keepDestination) {
      sessionStorage.removeItem(DESTINATION_KEY)
    }
    setSessionEnded(false)
    // Signing out lands on the sign-in screen, even right after creating an account.
    setAuthView('login')
    setToken(null)
    setUser(null)

    setWorkspaces([])
    setWorkspaceId(null)
    setWorkspacesError('')

    setOpenLog(null)
    if (!keepDestination) {
      setCurrentPage('incidents')
    }
  }, [])

  const expireSession = useCallback(
    (refused: string) => {
      // A late answer for a previous sign-in must not end the current one.
      if (localStorage.getItem('token') === refused) {
        // Do not discard the screen: ask for the password over it.
        setSessionEnded(true)
      }
    },
    []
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

  function leaveExpiredSession() {
    logout(true)
    setSignedOutNotice('Your session ended. Sign in to return to where you were.')
  }

  useEffect(() => {
    if (token) {
      sessionStorage.setItem(DESTINATION_KEY, JSON.stringify({ page: currentPage }))
    }
  }, [token, currentPage])

  const isAdmin = Boolean(user?.is_admin)
  useEffect(() => {
    // The sign-in screens need it; an administrator also needs it to know whether invitations apply.
    if (!token || isAdmin) {
      fetchAuthConfig().then(setAuthConfig)
    }
  }, [token, isAdmin])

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
    if (authView === 'signup' && authConfig.signup_available) {
      return (
        <SignupForm
          config={authConfig}
          onSignup={signup}
          onBack={() => setAuthView('login')}
          error={signupError}
          isWorking={isSigningUp}
        />
      )
    }
    return (
      <LoginForm
        onLogin={login}
        error={loginError}
        isLoggingIn={isLoggingIn}
        notice={signedOutNotice}
        onCreateAccount={authConfig.signup_available ? () => setAuthView('signup') : undefined}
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

          <button type="button" className="logout-button" onClick={() => logout()}>
            Log out
          </button>
        </div>
      </aside>

      <main className="main-content">
        {/* Keyed by workspace: switching throws away the old workspace's screens. */}
        {workspaceId !== null && currentPage !== 'workspace' && (
          <div key={workspaceId}>
            {currentPage === 'incidents' && <IncidentsPage client={client} canEdit={canEdit} onGoToDocuments={() => goToPage('documents')} />}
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

            {user?.is_admin && authConfig.registration === 'invite' && <InvitationsPanel client={client} />}
          </div>
        )}
      </main>

      {sessionEnded && (
        <ReauthDialog
          username={user?.username ?? usernameFromToken(token)}
          onSubmit={reauthenticate}
          onGiveUp={leaveExpiredSession}
          error={reauthError}
          isWorking={isReauthing}
        />
      )}
    </div>
  )
}

export default App