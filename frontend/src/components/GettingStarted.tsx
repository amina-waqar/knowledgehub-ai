import { useState } from 'react'

import { FoundBody } from './WhatWeFound'
import { SAMPLE_DESCRIPTION, SAMPLE_EVIDENCE } from '../sampleInvestigation'

type Props = {
  canEdit: boolean
  onGoToDocuments: () => void
  onStartIncident: () => void
}

const STEPS = [
  ['Upload your log files', 'Use the Documents page. Files stay in your own workspace.'],
  ['Describe the problem', 'Say what people see, in everyday words. No technical terms needed.'],
  ['Add when and where (optional)', 'A rough start time and the affected area narrow the search.'],
  ['Read what we found', 'You get evidence from your logs, what it might mean, and what to check next.'],
]

// Shown while a workspace has no incidents. Guidance only: it creates nothing.
function GettingStarted({ canEdit, onGoToDocuments, onStartIncident }: Props) {
  const [sampleOpen, setSampleOpen] = useState(false)

  return (
    <section className="panel getting-started" aria-label="Getting started">
      <h2>Find out what went wrong, step by step</h2>
      <ol className="steps">
        {STEPS.map(([title, text]) => (
          <li key={title}>
            <strong>{title}</strong>
            <span className="section-note"> {text}</span>
          </li>
        ))}
      </ol>

      {canEdit && (
        <div className="form-actions">
          <button type="button" className="btn btn-primary" onClick={onGoToDocuments}>
            Upload log files
          </button>
          <button type="button" className="btn" onClick={onStartIncident}>
            Describe a problem
          </button>
          <button type="button" className="btn" onClick={() => setSampleOpen((open) => !open)} aria-expanded={sampleOpen}>
            {sampleOpen ? 'Hide the sample' : 'See a sample investigation'}
          </button>
        </div>
      )}

      {sampleOpen && (
        <div className="sample" role="region" aria-label="Sample investigation">
          <p className="notice">
            <strong>This is an invented example.</strong> It is not your data, nothing here was saved, and it is not
            connected to your workspace.
          </p>
          <p className="prose">
            <em>Someone describes the problem:</em> {SAMPLE_DESCRIPTION}
          </p>
          <FoundBody data={SAMPLE_EVIDENCE} onOpenLog={() => {}} />
        </div>
      )}
    </section>
  )
}

export default GettingStarted
