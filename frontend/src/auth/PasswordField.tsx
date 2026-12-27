import { useId, useState } from 'react'

type Props = {
  id: string
  label: string
  value: string
  onChange: (value: string) => void
  autoComplete: 'current-password' | 'new-password'
  describedBy?: string
  invalid?: boolean
  placeholder?: string
}

// A password box with a visibility toggle. The toggle's name avoids the word
// "password" so that the field is still found by its own label.
function PasswordField({ id, label, value, onChange, autoComplete, describedBy, invalid, placeholder }: Props) {
  const [shown, setShown] = useState(false)
  const toggleId = useId()
  return (
    <div className="login-field">
      <label htmlFor={id}>{label}</label>
      <div className="password-row">
        <input
          id={id}
          type={shown ? 'text' : 'password'}
          value={value}
          onChange={(event) => onChange(event.target.value)}
          placeholder={placeholder}
          autoComplete={autoComplete}
          aria-describedby={describedBy}
          aria-invalid={invalid || undefined}
        />
        <button
          id={toggleId}
          type="button"
          className="password-toggle"
          aria-pressed={shown}
          aria-controls={id}
          onClick={() => setShown((current) => !current)}
        >
          {shown ? 'Hide' : 'Show'}
        </button>
      </div>
    </div>
  )
}

export default PasswordField
