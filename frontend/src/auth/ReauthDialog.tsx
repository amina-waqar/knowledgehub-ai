import { useEffect, useRef, useState } from 'react'

import PasswordField from './PasswordField'

type Props = {
  username: string | null
  onSubmit: (username: string, password: string) => void
  onGiveUp: () => void
  error: string
  isWorking: boolean
}

// Shown over the page when the session has ended. The page underneath stays
// mounted, so a half-typed question or form is still there once the person
// signs in again. The password lives only in this component's state.
function ReauthDialog({ username, onSubmit, onGiveUp, error, isWorking }: Props) {
  const [name, setName] = useState(username ?? '')
  const [password, setPassword] = useState('')
  const field = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    field.current?.focus()
  }, [])

  return (
    <div className="reauth-backdrop">
      <div className="reauth-dialog" role="dialog" aria-modal="true" aria-labelledby="reauth-title">
        <h2 id="reauth-title">Your session has ended</h2>
        <p>Sign in again to carry on. What you were working on is kept on this page.</p>
        <form
          onSubmit={(event) => {
            event.preventDefault()
            if (name.trim() && password && !isWorking) {
              onSubmit(name, password)
            }
          }}
        >
          <div className="login-field">
            <label htmlFor="reauth-username">Username</label>
            <input
              id="reauth-username"
              ref={field}
              value={name}
              onChange={(event) => setName(event.target.value)}
              autoComplete="username"
            />
          </div>
          <PasswordField
            id="reauth-password"
            label="Password"
            value={password}
            onChange={setPassword}
            autoComplete="current-password"
          />
          {error && (
            <p className="login-error" role="alert">
              {error}
            </p>
          )}
          <div className="reauth-actions">
            <button className="login-submit-button" type="submit" disabled={isWorking || !name.trim() || !password}>
              {isWorking ? 'Signing in...' : 'Sign in'}
            </button>
            <button type="button" className="link-button" onClick={onGiveUp}>
              Leave without signing in
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}

export default ReauthDialog
