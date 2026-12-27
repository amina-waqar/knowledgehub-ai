# Stage 3 backlog

Known gaps, accepted for local development. None is solved by later steps unless
it says so.

## Security

| Item | Risk | Possible next move |
|---|---|---|
| **Citations are not verified** | An answer can cite a source that does not support it, or a number that does not exist (seen once in the Step 5 probe). The UI labels citations unverified and flags unknown numbers. | Check each cited sentence against its source; evidence ranking (later stage). |
| **Destructive instructions in runbooks** | A poisoned or careless runbook is treated as the team's guidance: the command is shown with a warning, not removed. | Review or approval step for runbook uploads; flag destructive commands at upload. |
| **Detector false negatives** | It caught 0 of 8 held-out attacks; the evidence/question separation did the work. It is English-only and easy to reword around. | Treat as a signal only; do not rely on it. |
| **No rate limiting** | `ask`, log search, the summary and `POST /health/llm/inference` can be repeated to load the server or the model. | Per-user and per-workspace limits (Stage 6). |
| **No independent adversarial testing** | Attacks and defenses have the same author; 45 runs against one model at one setting. | Testing by someone who did not build it, including poisoned runbooks and multi-record attacks, and on every provider offered. |
| Output check is pattern-based | Unknown or obfuscated commands pass; a false match can withhold a whole answer. | Extend from real misses; keep reporting both error kinds. |
| Proxy and hosting logs | Search text in URLs can be recorded outside this process. | Configure the proxy, or move search to `POST` (API change). |
| Redaction misses some secrets | See `docs/rag.md`; stored old logs are unchanged. | Historical redaction script (needs approval). |
| Token in `localStorage` | Any script injected into the page could read it. The UI renders all content as text. | `HttpOnly` cookie plus CSRF protection (backend change). |

## AI answer quality (seen in manual testing, Step 6)

Found while testing the Step 6 interface with a local model. The frontend shows
the output as it is; it neither hides nor rewrites it. These are for the
evaluation stages, not for this step.

| Finding | What happened | Status |
|---|---|---|
| **Unsupported causal claim** | The model suggested a link between Redis latency and database locks. Nothing in the retrieved evidence established a relationship between them. | Not detected. The UI labels the answer as model-written and the evidence as separate, but no check compares a claim with its sources. Needs an evaluation set that scores unsupported claims. |
| **Nonexistent citation** | The model cited source [2] when only runbook source [1] existed. | Detected: the UI warns that the number is not among the retrieved sources, and keeps the text. A citation that exists but does not support its sentence is still not detected. |

### Evaluation findings from the second manual review

The model retrieved the database troubleshooting runbook, the database timeout
error and the slow Redis response warning, and the recommendation acknowledged
that evidence was missing and did not present an unconfirmed root cause as fact.
Observed problems:

| Finding | What happened |
|---|---|
| **Repetition** | Several troubleshooting recommendations were repeated within the one answer. |
| **Uneven use of evidence** | The answer concentrated on database troubleshooting and did not adequately use the Redis-specific evidence (the slow Redis response warning) that was retrieved. |
| **Assumed tooling** | It suggested monitoring tools without any evidence that they exist in the user's environment. |

Nothing was changed for these: not the model, the retrieval, or the prompt. For
the evaluation stage: score answers for repetition, for the share of retrieved
sources that the answer uses, and for recommendations that assume tools or
access the evidence does not establish.

Not started, on purpose: a RAG redesign, a model change, or an automated
evaluation. Candidates for later: a held-out question set with expected
sources, a per-claim support check, and comparison across models.

## Frontend (from Step 6)

- A revoked membership is noticed at the next request, not pushed; data already on screen stays until then.
- The document list is limited to 200 and has no paging or search.
- Page, filters and position are not in the URL, so a reload returns to Incidents.
- Upload shows elapsed time only: no byte progress and no server-side processing status.
- "Stop waiting" does not stop the server's model call.
- Viewers can see files but no past questions and answers.

### From the UI refinement

- The API still sends some timestamps without a zone (SQLite). The UI reads them as UTC; a client other than this one would have to do the same. Fixing it at the source is a small backend change.
- Model output supports paragraphs, headings, flat lists, bold, inline code and code blocks. Nested lists, tables, italics and links are shown as plain text.
- On a phone-width screen the log table scrolls sideways inside its box, as the message column needs room; there is no card layout for entries.
- A workspace name over 20 characters is shown in full under the selector; the selector itself shows it cut off.
- The responsive and overflow checks cover 11 widths in Chromium only. Zoom is checked as the equivalent window width, not by driving the browser's zoom.
- No screen-reader testing was done; accessibility was checked by contrast calculation, labels, keyboard focus and the roles Testing Library queries.
- The reload benchmark reads higher than the original polled baseline (102 to 112 ms against 63) and the cause is not isolated; the other actions are at or below it. The original interface cannot be run again, so there is no like-for-like test. See `frontend.md`.
- Opening a large log is limited by the summary query (about 87 ms for 50,000 entries, after a first request of about 200 ms); the table is shown before it. The summary is a backend matter.
- Static assets are served without compression or cache headers by the application itself. A hosted deployment may add them in front; this was not checked or changed.
- A reload asks for the workspace list before the incident list, because the list needs the workspace. Starting both together would save about 25 ms and needs a retry for a stale remembered workspace.

## From Milestone 1 (investigation engine)

- E-mail addresses and IP addresses are not redacted by log ingestion (only
  credentials are); they appear in example messages and evidence.
- Plain-word identifiers (user names, carrier names) split message groups.
- One correlation id per entry; a side table is the smallest fix if needed.
- Competing explanations are reported only from a small hand-written rule list; misleading descriptions (wrong component) remain weak (fresh-set P@5 0.07).
- Before an external beta: mask e-mail/IP addresses and usernames, decide retention, review what goes to a hosted model.
- A 3B local model ignores the citation instruction; measure a stronger model before relying on citations.
- Descriptions that name the wrong component or none give weak results; ask for
  a start time and service, or let the AI question refine the search.
- Template hash collisions across files are not detected.
- Backfill (`scripts/backfill_log_templates.py`) has only run on temporary
  databases; run it with `--database-url` on a copy first.
- Ingestion is 25-27% slower on SQLite at 10k and 100k entries (measured, synthetic); no measurable difference on PostgreSQL. Template computation is about 65-75 microseconds per entry.
- Next product milestone: guided incident intake (ask for symptom, start time, affected service in plain words), a timeline view, saving a conclusion with the evidence it cites, and a first-run walkthrough.
- A cache of per-workspace template statistics would be needed beyond a few
  million entries.

---

## Second cycle additions

| Item | Status |
|---|---|
| Rotate the administrator credentials exposed earlier; new `SECRET_KEY` | **Deployment blocker**, not done by the application. |
| Email verification, password recovery | Designed in `docs/authentication.md`; needs a mail provider and approval. |
| Refresh tokens and session revocation | Designed, not built; needs a table and a cookie decision. |
| Shared rate-limit store for multi-worker deployments | Not built; the in-memory limiter is per process. |
| Citation support is a word-overlap heuristic | An entailment or second-model check would be better; both cost more than they earn at this size. |
| Raw log entries are not pseudonymised on the explorer page | Needs a role-based decision. |
| Stored logs still contain emails, addresses and usernames | A backfill/redaction script, with approval, if the policy requires it. |
| Weak-seed expansion (strict xfail in `tests/test_manual_defects.py`) | Hypothesis recorded; not changed after the frozen set was scored. |
| Service coverage not improved on unseen data (+0.004) | Open. |
| Misleading descriptions regressed on one development set | Open. |
| Default model not changed; qwen2.5:7b and phi4-mini installed locally for comparison | The decision needs a larger independent question set. |
| No independent adversarial testing of the new surfaces | Still wanted: signup, invitations, the re-authentication dialog, pseudonym bypasses. |
