import type { ReactNode } from 'react'

// The branded two-panel frame shared by the sign-in and create-account views.
function AuthLayout({ label, title, intro, children }: { label: string; title: string; intro: string; children: ReactNode }) {
  return (
    <div className="login-page">
      <section className="login-brand-panel">
        <div className="login-brand-top">
          <div className="login-logo-mark">
            <span></span>
            <span></span>
          </div>
          <p className="login-product-name">LogLens AI</p>
        </div>

        <div className="login-brand-copy">
          <p className="login-eyebrow">INCIDENT INTELLIGENCE</p>
          <h1>
            Find the signal
            <br />
            inside the noise.
          </h1>
          <p className="login-brand-description">
            Investigate incidents, trace supporting evidence, and reason across operational knowledge from one
            focused workspace.
          </p>
        </div>

        <div className="login-system-status">
          <span className="status-dot"></span>
          <div>
            <p>Investigation workspace</p>
            <span>Secure authenticated access</span>
          </div>
        </div>
      </section>

      <section className="login-form-panel">
        <div className="login-form-container">
          <div className="login-heading">
            <p className="login-small-label">{label}</p>
            <h2>{title}</h2>
            <p>{intro}</p>
          </div>
          {children}
          <div className="login-footer">
            <span className="login-footer-line"></span>
            <p>LogLens AI · Incident Response Console</p>
          </div>
        </div>
      </section>
    </div>
  )
}

export default AuthLayout
