import { useState } from 'react'

import AuthLayout from '../auth/AuthLayout'
import PasswordField from '../auth/PasswordField'
import type { AuthConfig } from '../auth/authApi'

type Props = {
  config: AuthConfig
  onSignup: (input: { username: string; email: string; password: string; inviteCode: string }) => void
  onBack: () => void
  error: string
  isWorking: boolean
}

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/
const USERNAME = /^[A-Za-z0-9][A-Za-z0-9._-]{2,39}$/

function SignupForm({ config, onSignup, onBack, error, isWorking }: Props) {
  const [username, setUsername] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [inviteCode, setInviteCode] = useState('')
  const [tried, setTried] = useState(false)

  const problems: Record<string, string> = {}
  if (!USERNAME.test(username.trim())) {
    problems.username = config.username_requirements || 'Choose a username of 3 to 40 characters.'
  }
  if (!EMAIL.test(email.trim())) {
    problems.email = 'Enter a valid email address.'
  }
  if (password.length < 10) {
    problems.password = 'Use at least 10 characters.'
  }
  if (confirm !== password) {
    problems.confirm = 'The two passwords do not match.'
  }
  if (config.invite_required && !inviteCode.trim()) {
    problems.invite = 'Enter the invitation code you were given.'
  }
  const show = (field: string) => (tried ? problems[field] : undefined)

  function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setTried(true)
    if (Object.keys(problems).length > 0 || isWorking) {
      return
    }
    onSignup({ username, email, password, inviteCode })
  }

  return (
    <AuthLayout
      label="CREATE YOUR ACCOUNT"
      title="Get started"
      intro="You get a private workspace of your own. Nothing you upload is visible to anyone else."
    >
      <form className="login-form" onSubmit={handleSubmit} noValidate aria-busy={isWorking}>
        <div className="login-field">
          <label htmlFor="signup-username">Choose a username</label>
          <input
            id="signup-username"
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            autoComplete="username"
            aria-invalid={show('username') ? true : undefined}
            aria-describedby="signup-username-help"
          />
          <p id="signup-username-help" className={show('username') ? 'field-help field-problem' : 'field-help'}>
            {show('username') ?? config.username_requirements}
          </p>
        </div>

        <div className="login-field">
          <label htmlFor="signup-email">Email address</label>
          <input
            id="signup-email"
            type="email"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            autoComplete="email"
            aria-invalid={show('email') ? true : undefined}
            aria-describedby="signup-email-help"
          />
          <p id="signup-email-help" className={show('email') ? 'field-help field-problem' : 'field-help'}>
            {show('email') ?? 'Not shown to other people. It is not verified yet.'}
          </p>
        </div>

        <PasswordField
          id="signup-password"
          label="Choose a password"
          value={password}
          onChange={setPassword}
          autoComplete="new-password"
          describedBy="signup-password-help"
          invalid={Boolean(show('password'))}
        />
        <ul id="signup-password-help" className="field-help requirements">
          {config.password_requirements.map((rule) => (
            <li key={rule}>{rule}</li>
          ))}
        </ul>
        {show('password') && (
          <p className="field-help field-problem" role="alert">
            {show('password')}
          </p>
        )}

        <PasswordField
          id="signup-confirm"
          label="Repeat the password"
          value={confirm}
          onChange={setConfirm}
          autoComplete="new-password"
          invalid={Boolean(show('confirm'))}
        />
        {show('confirm') && (
          <p className="field-help field-problem" role="alert">
            {show('confirm')}
          </p>
        )}

        {config.invite_required && (
          <div className="login-field">
            <label htmlFor="signup-invite">Invitation code</label>
            <input
              id="signup-invite"
              value={inviteCode}
              onChange={(event) => setInviteCode(event.target.value)}
              autoComplete="off"
              spellCheck={false}
              aria-invalid={show('invite') ? true : undefined}
              aria-describedby="signup-invite-help"
            />
            <p id="signup-invite-help" className={show('invite') ? 'field-help field-problem' : 'field-help'}>
              {show('invite') ?? 'Each code works once and expires.'}
            </p>
          </div>
        )}

        {error && (
          <p className="login-error" role="alert">
            {error}
          </p>
        )}

        <button className="login-submit-button" type="submit" disabled={isWorking}>
          <span>{isWorking ? 'Creating your workspace...' : 'Create account'}</span>
        </button>
      </form>

      <p className="auth-switch">
        Already have an account?{' '}
        <button type="button" className="link-button" onClick={onBack}>
          Sign in
        </button>
      </p>
    </AuthLayout>
  )
}

export default SignupForm
