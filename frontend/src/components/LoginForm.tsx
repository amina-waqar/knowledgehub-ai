import { useState } from 'react'

import AuthLayout from '../auth/AuthLayout'
import PasswordField from '../auth/PasswordField'

type LoginFormProps = {
  onLogin: (username: string, password: string) => void
  error: string
  isLoggingIn: boolean
  // Shown above the form, for example after a session ended.
  notice?: string
  // Present only when the server is currently accepting new accounts.
  onCreateAccount?: () => void
}

function LoginForm({ onLogin, error, isLoggingIn, notice, onCreateAccount }: LoginFormProps) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')

  function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!username.trim() || !password || isLoggingIn) {
      return
    }
    onLogin(username, password)
  }

  return (
    <AuthLayout
      label="WORKSPACE ACCESS"
      title="Welcome back"
      intro="Sign in to investigate system incidents and review operational evidence."
    >
      {notice && (
        <p className="login-notice" role="status">
          {notice}
        </p>
      )}

      <form className="login-form" onSubmit={handleSubmit} aria-busy={isLoggingIn}>
        <div className="login-field">
          <label htmlFor="username">Username</label>
          <input
            id="username"
            type="text"
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            placeholder="Enter your username"
            autoComplete="username"
          />
        </div>

        <PasswordField
          id="password"
          label="Password"
          value={password}
          onChange={setPassword}
          autoComplete="current-password"
          placeholder="Enter your password"
          describedBy={error ? 'login-error' : undefined}
          invalid={Boolean(error)}
        />

        {error && (
          <p className="login-error" id="login-error" role="alert">
            {error}
          </p>
        )}

        <button className="login-submit-button" type="submit" disabled={isLoggingIn || !username.trim() || !password}>
          <span>{isLoggingIn ? 'Signing in...' : 'Enter workspace'}</span>
          {!isLoggingIn && (
            <span className="login-button-arrow" aria-hidden="true">
              →
            </span>
          )}
        </button>
      </form>

      {onCreateAccount && (
        <p className="auth-switch">
          New here?{' '}
          <button type="button" className="link-button" onClick={onCreateAccount}>
            Create an account
          </button>
        </p>
      )}
    </AuthLayout>
  )
}

export default LoginForm
