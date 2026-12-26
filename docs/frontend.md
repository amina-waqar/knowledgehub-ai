# Frontend (Stage 3, Step 6, with the UI refinement)

React 19 and TypeScript, built by Vite, no router, no state library and no UI or
CSS framework. The backend serves the built files from `frontend/dist`.

## Components

```
App                       sign-in, current user, workspaces, navigation
├─ LoginForm
├─ WorkspaceSelector      select, role, the whole name when it is long
├─ <div key={workspaceId}>          everything below is thrown away on switch
│  ├─ IncidentsPage       list and create
│  │  └─ IncidentDetail   ask, wait, feedback
│  │     ├─ AiAnswer      recommendation, safety notices, retrieved evidence
│  │     │  └─ FormattedAnswer   the model's text as a few safe blocks
│  │     └─ LogExplorer   a log opened from the evidence
│  ├─ DocumentsPage       list, metadata
│  │  ├─ UploadForm       upload, processing state, ingestion result
│  │  ├─ DeleteConfirmation
│  │  └─ LogExplorer      one log file
│  │     ├─ LogSummaryPanel   totals, ingestion details, frequent messages
│  │     ├─ LogFilterBar      severity, service, time, debounced search
│  │     └─ LogEntryTable     normalised entries, parsing status
│  └─ AnalyticsPage
└─ WorkspaceMembers
```

| Module | Job |
|---|---|
| `api.ts` | `createClient`: one token and one workspace per client; turns failures into `ApiError`; reports `401` and lost access |
| `hooks/useApiData.ts` | GET with cancellation; an old answer can never replace a newer one |
| `logQuery.ts` | filters → URL of one page |
| `format.ts` | times, sizes, counts and plurals |
| `answerFormat.ts` | model text → blocks (see "Showing model output safely") |
| `components/Breadcrumb.tsx`, `Timestamp.tsx` | shared pieces used by every page |

For later stages: clustering or anomaly results can be further panels beside
`LogSummaryPanel`; incident correlation and evidence ranking change what
`AiAnswer` lists. Nothing for them is built yet.

## Design system

Everything visual comes from variables in `src/index.css`; `src/App.css` only
uses them. Changing a colour, a space or a radius is one edit.

| Token group | Values |
|---|---|
| Spacing | `--space-1..6` = 4, 8, 12, 16, 24, 32 px |
| Radii | `--radius-sm` 4 px (badges, notices), `--radius-md` 6 px (controls, panels) |
| Controls | `--control-height` 36 px, `--control-height-sm` 30 px; one focus style (2 px outline, or a ring on inputs) |
| Type | `--text-xs` .8125rem (13 px), `-sm` .875 (14), `-base` 1 (16), `-lg` 1.3125 (21), `-xl` 1.75 (28), `-metric` 2 (32); mono for log text, IDs and levels |
| Colour | off-white page, white surfaces, dark green sidebar `#17211f`, gold `#d99437` for the active item, teal for links and focus |
| Status | danger, warning, success, each as an ink and a soft background |

Contrast was computed rather than judged: text pairs are at least 4.5:1 and
control borders at least 3:1 on the surfaces they sit on (the lowest text pair
is placeholder text at 4.66:1). Status never relies on colour alone: severity
badges say "Severity: High", levels print `ERROR` or `WARN`, a warning notice
starts with a bold sentence, and a citation says "Cited by the answer
(unverified)".

Buttons are `btn` plus `btn-primary`, `btn-danger` (the confirming button only)
or `btn-danger-outline` (a destructive entry point). Deleting is therefore always
red, and navigation never is.

### Typography

The existing font stack is unchanged. Sizes follow the use:

| Use | Size |
|---|---|
| Body text, sidebar navigation, form controls | 16 px |
| Page heading (h1) | 28 px |
| Section heading (h2) | 21 px |
| Form labels, table cells, metadata, timestamps, notes | 14 px |
| Badges, table column headers, grounding status | 13 px |
| Metric figures | 32 px |

Prose and model output have a line height of 1.5 and 1.6. Tables stay at 14 px
with 8 px of vertical padding, so a page of 50 entries is not much taller than
before. Secondary text moved from `#66726e` to `#5b6763`: the old colour was
4.35:1 on a table header, under the 4.5:1 that text needs; the new one is at
least 5.13:1 on every surface it is used on.

## Application shell and layout

The old stylesheet kept the Vite template's `#root { width: 1126px; margin: 0
auto; text-align: center }`, which is why the sidebar floated away from the edge
and headings were centred. It is gone.

- `.app` is a two-column grid: `248px minmax(0, 1fr)`. The sidebar is
  `position: sticky; height: 100vh`, so it is flush with the left edge and always
  as tall as the window.
- `minmax(0, 1fr)` and `.main-content { min-width: 0 }` matter: without them a
  wide table or an unbroken string makes the column as wide as its content and
  the whole page scrolls sideways.
- The content area is the only place that scrolls. Tables scroll inside
  `.table-scroll`; long text uses `overflow-wrap: anywhere`.
- Prose is capped at `68ch` (`--prose-width`); tables, filters and evidence use
  the full width.
- The incident investigation is the one centred screen: `.page-centered` is a
  column of at most 52rem in the middle of the main panel, with its text still
  left-aligned, and model output is capped at 72ch inside it. Documents,
  Analytics and the Log Explorer use the whole panel, including a log opened from
  an investigation. `e2e/layout.spec.ts` checks both at every width above the
  sidebar breakpoint.
- Every grid (`.page`, `.page-header`, `.section`, `.investigation`) declares
  `grid-template-columns: minmax(0, 1fr)`. A grid's implicit column is `auto`,
  which grows to the widest unbreakable child, so a long breadcrumb title pushed
  the whole page past a 320 px window once the text got larger.
- The active workspace and role are in the sidebar (the select, "Your role",
  and the whole name when it is over 20 characters, because a select truncates).
  The old "Workspace: …" line above every page is gone.
- Detail pages use a breadcrumb: `Documents / Checkout log`, or `Incidents /
  Outage / Checkout log` for a log opened from an investigation. Each ancestor
  is a button.

### Responsive behaviour

Two mechanisms, for two questions:

| Question | Mechanism |
|---|---|
| Should the sidebar be a sidebar? | Viewport media queries: at 860 px and below it becomes a top bar (brand and log out, workspace, navigation); at 480 px and below the four navigation items sit two by two so none is cut off |
| How wide should this filter bar, card row or table be? | Container queries on `.main-content` (`container: main / inline-size`), so a component reacts to the room beside the sidebar rather than to the window |

Filters: four fields across; below 900 px of content the search takes a full row
and service and the two dates share the next, three across; below 600 px the
dates share a row; below 380 px one column. No field is ever left alone on a
line.

Increased browser zoom does not need separate code: 200% at a 1280 px window
leaves a 640 CSS-pixel page, which is the 640 px case. The layout spec
(below) checks 11 widths, including 960, 640 and 320 px, for exactly this.

## Showing model output safely

`answerFormat.ts` reads the answer line by line and produces blocks: paragraph,
heading, numbered or bulleted list, code block. Inside text it recognises
`` `code` `` and `**bold**`. Nothing else is interpreted.

- **No HTML is ever produced.** The blocks are drawn by `FormattedAnswer.tsx` as
  React elements, and React inserts every string as a text node, escaping it.
  `<script>` or `<img onerror=…>` in an answer is shown as those characters. There
  is no `dangerouslySetInnerHTML` anywhere in the app.
- **No links.** `[text](url)`, `<https://…>` and bare URLs are not recognised, so
  they stay as literal characters and cannot be clicked. Images likewise.
- **Unsupported or broken formatting stays text**: tables, nested lists, an
  unclosed code fence, a lone `**`.
- **Nothing is dropped.** Only the formatting characters are consumed. Citations
  such as `[2]`, safety notices and the invalid-citation warning come from the
  original text and are unchanged.
- No dependency was added: the subset is about 110 lines. A fuller Markdown
  library would parse more shapes (and so have more ways to surprise), which is
  the wrong trade for untrusted text. If richer output is wanted later, that is
  a decision to take with the options in front of you.

## Document metadata and navigation

A log can be opened from the document list or from an investigation's evidence.
Before the refinement only the first had the file name, size, upload time and
status, because they came from the document list that the page had loaded, and
the evidence path has no list.

`GET /logs/{id}/summary` now includes a `document` object (title, status, upload
time with an explicit UTC offset, file name, size). `LogExplorer` reads
everything from it, so both paths show the same thing, in one request, and the
document list is not fetched for it. The summary is authorised by the same
workspace-scoped lookup as the rest of the endpoint, so another workspace's
document is a `404` as before.

Return navigation is the breadcrumb: the first item of the trail leads to the
list, the next to the investigation. An opened log renders inside
`IncidentDetail` while the investigation stays mounted but `hidden`, so the
question, the answer and the feedback state are still there on return and no
second model call happens. (`[hidden]` is forced to `display: none` in
`index.css`, because component rules such as `display: grid` would otherwise
override it.)

## Times

The API sends some timestamps without a zone: SQLite returns what it stored,
which is UTC, and the serialised value has no `Z`. A browser reads a zone-less
string as local time, so uploads, incidents and answers displayed hours off
(8 hours for a Pacific-time user). PostgreSQL returns an offset, so it looked
right there.

- `parseServerTime` treats a time with no zone as UTC and leaves one that has a
  zone alone. The stored values are untouched; nothing was migrated.
- When something happened in the app: `Timestamp` shows it in the viewer's zone
  with the zone named (`Dec 16, 2026, 10:38 PM PST`), and the UTC time as a
  tooltip. The `<time>` element's `datetime` is the UTC instant.
- Log data stays in UTC, labelled `UTC`, which is also what the filters mean.

## Life of a request

Choosing `ERROR` in the log explorer:

1. **Event.** `LogFilterBar` calls `onChange({ levels: ['ERROR'] })`.
2. **State.** `LogExplorer` stores the new filters and resets to offset 0 in the
   same update, so no request is made for an old page of a new filter.
3. **Path.** `entriesPath` builds
   `/logs/7/entries?level=ERROR&include_total=true&limit=50&offset=0`.
4. **Hook.** `useApiData` sees a new path: its cleanup aborts the previous
   request, then it calls `client.request`.
5. **Client.** Adds `Authorization: Bearer …` and `X-Workspace-Id`.
6. **Server.** Request-size middleware → CORS → parameter validation →
   `get_current_user` (token) → `get_membership` (workspace) → `log_document`
   (role, and the file is in this workspace) → one page of rows → redaction →
   JSON. See `logs-api.md`.
7. **Answer.** `200`: stored against the path that asked for it. `401`: back to
   sign-in. `403`, or `404 Workspace not found`: the workspace list is reloaded,
   once, and the screen follows the new role or workspace. Anything else: the
   server's message with a "Try again" button.
8. **Render.** The table is redrawn. All text goes through React, which escapes
   it.

A search differs at step 1: the box keeps its own text and sends it 300 ms after
typing stops, so typing neither sends requests nor redraws the table.

Writes (create, upload, delete, ask, feedback) call `client.request` directly
from the event handler. The button is disabled while one is running.

### Why switching workspace is safe

- The client is rebuilt, and the screens are keyed by workspace, so React
  unmounts them: entries, answers, filters and forms are gone.
- Their pending reads are aborted; anything that still arrives has no component
  to update.
- Each client keeps the workspace it was made for, so a slow write goes where it
  was started, not where the user is now.
- The server checks membership on every request. The UI only decides what to
  show.

The refinement kept all of this: it changed markup, classes and one response
field, not the client, the hook or the keying.

## Security decisions

| Decision | Why |
|---|---|
| Never `dangerouslySetInnerHTML`; model text becomes a few blocks drawn as React text; no links | Uploaded files and model output are untrusted |
| Recommendation and evidence in separate, labelled blocks | So quoted text is not mistaken for advice |
| Citations labelled unverified; unknown numbers flagged; similarity called a retrieval score | The server does not check them, and the score is not confidence |
| With no answer, a source says "No answer was generated" (or "Answer withheld"), never "Not cited by the answer" | A source cannot be uncited by an answer that does not exist |
| An unavailable model gets a warning box, not an answer card, and the evidence stays | It is not a diagnosis |
| Raw lines requested only when asked, then shown collapsed | Largest and least processed text |
| No streaming | Text must pass the output check before anyone sees it |
| Nothing is ever executed or copied to a shell | A person decides |
| `can_manage` comes from the server | The UI cannot know `UPLOADS_REQUIRE_GLOBAL_ADMIN`; the endpoints still check |

Behaviour change from Step 6: owners and admins of a workspace see upload and
delete even if they are not global admins (before, the UI required both). This
matches what the server already allowed. Set `UPLOADS_REQUIRE_GLOBAL_ADMIN=true`
to keep uploads to global admins.

Limitations are in `backlog.md`.

## Tests

```powershell
cd frontend
npm test            # Vitest and Testing Library, no server
npm run lint
npm run build
npm run test:e2e    # Chromium against a real backend on a temporary database
$env:PERF="perf.json"; npm run test:e2e -- performance   # timings, about 1 minute
$env:SCREENSHOT_DIR="$env:TEMP\loglens-shots"; npm run test:e2e -- layout   # also saves screenshots
```

Run them from a path spelled with a capital drive letter (`C:\…`); with `c:\…`
Vitest fails with "failed to find the current suite". `test:e2e` leaves an e2e
build in `dist`; run `npm run build` afterwards. The e2e server keeps its
database and uploaded files in the system temporary directory.

What the suites cover that matters most:

| Suite | Checks |
|---|---|
| `AiAnswer.test.tsx` | evidence stays when the model is unavailable; "No answer was generated"; invalid citation warning beside formatted text; the formatting subset; seven script, handler, iframe, link and image payloads shown as text |
| `answerFormat.test.ts`, `format.test.ts` | the parser's rules and edge cases; zone-less, UTC and offset times, daylight saving, another zone, plurals |
| `LogExplorer.test.tsx` | same file details from the list and from evidence, in one request and without fetching the list; return to the investigation without a second model call; every severity listed; all ingestion fields; singular counts; stale answers |
| `e2e/layout.spec.ts` | at 11 widths from 1920 to 320 px: no page-level horizontal overflow, nothing outside the window except inside a scroll container, the sidebar flush left and full height, navigation and log out reachable; the investigation centred and at most 52rem wide while Documents, Analytics and the Explorer fill the panel; keyboard focus visible |

## Performance

`e2e/performance.spec.ts`: Chromium against the real server on a temporary
SQLite database, one log of 50,000 entries, everything on one Windows laptop
(Intel Core Ultra 9 288V, 8 cores). Raw output, final run:
`benchmarks/step6-corrections-frontend-performance.json`; the same run with
every stylesheet replaced by an empty one:
`benchmarks/step6-corrections-frontend-performance-styles-emptied.json`; the
earlier runs: `step6-refinement-frontend-performance.json`,
`step6-frontend-performance.json`.

### Why the first comparison was unreliable

The original baseline, and the first refinement run, timed an action with
Playwright's own wait, which checks for the result at 0, 100, 250 and 500 ms. A
result that appears a few milliseconds after a check is reported about 100 ms
later (the observed reload samples in the final run range from 51 to 156 ms
around a true page-ready time of about 77 ms). The wait also includes
Playwright's own work around a click: scrolling, waiting for the button to stop
moving. Both are in every figure from that method, and a small real change can
move a figure by a large step. The benchmark now takes three readings:

| Reading | From | To |
|---|---|---|
| visible | the browser's own click or input event | the expected text is in the document |
| painted | the same | the second animation frame after that (adds up to about 30 ms at 60 Hz) |
| polled | before Playwright's action | Playwright sees the text (the old method, kept for comparison) |

Requests are read from the browser's resource timing, which splits each one
into when it was sent, how long the server took to start answering ("backend
wait"), and the download. What is left is the page's own work: "render after
the last response".

### What was measured

Thirty samples per action (ten cold page loads), medians and 95th percentiles.
A cold page load uses a new browser context, so the page, script and styles all
come over the network; a warm load is a reload with them cached. The server is
warm for every action after the first Documents and Explorer open of a run.

| Action | Sent after input | Backend wait | Page work after response | Visible, median (p95) | Painted, median |
|---|---:|---:|---:|---:|---:|
| Page load, cold | | | | 192 (259) | 205 |
| Page load, warm (3 requests) | 31 | 8 to 12 | | 77 (120) | 100 |
| Open Documents | 0.8 | 7.8 | 3.0 | 13 (33) | 42 |
| Open a log file | 1.6 | 38.9 | 2.6 | 48 (57) | 75 |
| Filter by severity | 1.1 | 35.5 | 10.2 | 50 (69) | 74 |
| Search, 12 characters typed | 783 | 73.6 | 2.1 | 870 (904) | 884 |
| Next page | 1.1 | 12.5 | 5.8 | 21 (30) | 43 |

All figures in milliseconds. Search includes the typing itself and the 300 ms
debounce; one request is sent for the whole word. The page's own work after the
answer arrives is 2 to 10 ms for every action.

Comparison with the earlier figures, on the same polled method (medians; the
range is across the four runs of this session):

| Action | Original baseline | First refinement run | This session, polled | Requests |
|---|---:|---:|---:|---:|
| Reload to incident list | 63 | 127 | 102 to 112 | 3 |
| Open documents | 65 | 153 | 55 to 68 | 1 |
| Open a log file | 205 | 338 | 101 to 110 | 2 |
| Filter by severity | 92 | 169 | 97 to 110 | 1 |
| Search | 935 | 1,020 | 950 to 964 | 1 |
| Next page | 100 | 115 | 84 to 88 | 1 |

### Findings

1. **The machine's speed varied by up to 2.6 times, and the earlier slowdown
   followed it.** A fixed loop in the page took 13.7 to 15 ms in steady state
   but 27 and 38 ms at the start of two of four runs (right after the log was
   ingested). The same unchanged backend calls took twice as long in those
   first passes (summary 206 against 87 ms, first page 38 against 15 ms). The
   first refinement run happened in such a state.
2. **Spacing between requests doubles server time, with no browser involved.**
   One request, replayed from the page 30 times: 14.7 ms back to back, 31.6 ms
   with 250 ms between requests. The application's own filter request took 31.5
   to 33.1 ms. The same difference shows from Node (15 against 37 ms). A person
   clicking is the second case, so the backend wait in the table above is the
   realistic one, and a tight benchmark loop understates it. This is a property
   of the processor's power state on this laptop; it was not investigated
   further.
3. **Styling is not the cost.** With every stylesheet empty, no action got
   faster (Documents 17 ms against 13, severity filter 47 against 50, next page
   23 against 21; reload is not comparable because intercepting the request adds
   time). The layout and style work for the new design is within noise.
4. **The rendering share is small.** After the last response arrives, the page
   needs 2 to 10 ms to put the result in the document, and another frame to
   paint it. The backend wait is 60 to 80% of every action.
5. **Opening the Explorer sends the summary and the first page together and
   shows the table first.** The summary (about 87 ms for 50,000 entries, the
   slowest call) arrives after the table; the first page is not slowed by it
   (19 ms with the summary running, from Node).
6. **A reload has one dependent request.** `/me` and `/workspaces` are sent
   together at about 31 ms and answered at about 48. `/incidents` is sent at
   about 64 and answered at about 75, because it needs the selected workspace.
   That is 27 ms of the 77. It is unchanged from before and it is not
   unnecessary: the workspace comes from the server's answer, and it is checked
   there. Sending the request early with the remembered workspace would save
   about 25 ms but add a request that has to be retried when the remembered
   workspace is stale; this was not done.

### What this does not show

- The original interface cannot be run again, so no like-for-like measurement
  of it exists. The only part of the old figures that could be compared is the
  polled method, and its steps are as large as the differences in question. The
  reload is the one figure that still reads higher than the baseline (102 to 112
  against 63) and the cause is not isolated: the page is ready at about 77 ms,
  and a polled figure at or below 63 would need the result before the browser's
  load event. Nothing in the evidence points at the new code.
- No performance change was made, because nothing measured pointed to the UI.
- These are warm, local, single-machine figures. There is no network delay.
  Assets are served uncompressed by the application and with no explicit cache
  headers (this was not changed, and a hosted deployment may compress them in
  front of the application).
- Bundle: JavaScript 231 to about 241 KB (71 to 73 KB gzipped); CSS 23 to 29 KB
  (about 5.4 KB gzipped).
- A page of 50 entries is about 10 KB.
- Nothing here calls a model. The model latency baseline is in `rag.md`.

## Manual verification

This uses its own database and upload directory, so existing data is not read or
changed. In PowerShell, from the project directory:

```powershell
cd frontend; npm run build; cd ..

$env:DATABASE_URL = "sqlite:///./manual_check.db"
$env:UPLOAD_DIR = "manual_check_uploads"
$env:LLM_PROVIDER = "ollama"; $env:LLM_TIMEOUT_SECONDS = "600"

venv\Scripts\python.exe migrate.py
venv\Scripts\python.exe -m uvicorn main:app --port 8765
```

Set both `DATABASE_URL` and `UPLOAD_DIR`, in every window that runs the server
or `recover_uploads.py`. Variables set in the shell take priority over `.env`.

In a second window, create an account:

```powershell
$body = @{ username = "check"; email = "check@example.com"; password = "manual-check-pass" } | ConvertTo-Json
Invoke-RestMethod http://127.0.0.1:8765/auth/signup -Method Post -ContentType application/json -Body $body
```

Open `http://127.0.0.1:8765`, sign in as `check`, then:

1. **Documents:** upload `sample_data/sample.log`, then the same file again. The
   second is refused with a link to the first. Upload times show your local time
   and zone.
2. **Explore entries:** filter by severity, service and time; search; page. Raw
   lines appear only after "Load raw lines". Open "Ingestion details" and "Most
   frequent messages".
3. Upload `sample_data/database_runbook.txt`; a file appears in
   `manual_check_uploads`. Create an incident and ask about it. Check the
   waiting state, the recommendation (lists and code shown as formatted text),
   and the separate evidence.
4. **Open log file** from the evidence: the file name, size, upload time and
   status match what Documents shows. Use the breadcrumb to return to the
   investigation: the answer is still there and no new model call was made.
5. Stop Ollama and ask again: a "model is unavailable" box, no answer card, the
   evidence still listed with "No answer was generated".
6. Create a second workspace: documents and incidents are empty. Switch back.
7. Delete the runbook: nothing happens until "Delete permanently", and then its
   file leaves `manual_check_uploads`.
8. In the browser console run `localStorage.setItem('token','x')` and reload:
   the sign-in screen says the session expired.
9. Resize the window (or zoom to 200%): the sidebar becomes a top bar below
   860 px; the page never scrolls sideways; only the log table scrolls inside its
   box.

Afterwards stop the server, then:

```powershell
Remove-Item manual_check.db
Remove-Item manual_check_uploads -Recurse
```

and close both windows, which discards the variables.

## Investigation page and recurring problems (Milestone 1)

The incident page opens with "What we found in your logs": a one-line strength
statement, when it appears to have started, the services seen, the top three
pieces of evidence (the rest behind "Show N more", reasons behind "Why this was
chosen"), what to check next and what is still unknown. It loads from
`/incidents/{id}/evidence` without waiting for the model and is keyed by incident
so one incident's evidence is never shown on another. The new-incident form has
an optional start time under "More details". The log page replaces "Most
frequent messages" with "Recurring problems", which can filter the entries to
one group.

Corrections pass: the summary is now ordered as what the logs show, possible
explanations (with a note when more than one fits equally well), evidence that
does not fit together, numbered supporting evidence (first three, then "Show N
more"), what to check next, and what is still unknown. After a question the
whole summary folds into a closed "What we found in your logs (before the
question)" disclosure, so the same evidence is no longer shown twice; citations,
drilldowns and navigation are unchanged. Guesses from everyday wording are
labelled as guesses.

Known friction: the "Why this was chosen" disclosure is wide on desktop; no way
yet to edit the start time of an existing incident. Proposed for the next
product milestone (not built): a guided intake that asks in plain words what
people see, when it started and which part is affected; a timeline of the
evidence; saving a conclusion together with the evidence it relied on; and a
short first-run walkthrough. A first-time-user review was done by reading the
page against the questions "what seems to be happening, what supports it, what
should I check, what is unknown"; no real users were observed.

---

# Second cycle: sign-in, sign-up, onboarding and fixes

## Authentication screens

- `LoginForm` (sign in) and `SignupForm` (create account) are separate views sharing `auth/AuthLayout`.
  `App` asks `GET /auth/config` and offers "Create an account" only when the server allows it; if the request
  fails the screen shows sign-in only. The server decides, not the screen.
- `auth/PasswordField`: a Show/Hide toggle (`aria-pressed`, `aria-controls`); its name avoids the word
  "password" so the field is still found by its label. Sign-up has a repeat field, the server's password
  requirements, field-level messages tied to inputs with `aria-describedby` and `aria-invalid`, an invitation
  field only in invite mode, and a busy state (`aria-busy`, disabled button). After sign-up it signs in with the
  same details (kept in memory only) and lands in the new private workspace.
- The error for a duplicate account is the server's generic text; the screen does not add any hint.

## A session that ends

`App` no longer logs out on a 401. It shows `auth/ReauthDialog` ("Your session has ended") over the page, which
stays mounted, so a question being written or a list in view is still there. Signing in as the same user swaps
the token; signing in as someone else is refused ("Sign in as X to keep your work"); "Leave without signing in"
returns to the sign-in screen and, after the next sign-in, to the same page. `sessionStorage` holds only the page
name. Nothing typed, no password, invitation code or token is written to browser storage (tests check this).
Not preserved: a request that was in flight when the token expired (it fails; the person asks again).

## First-time guidance

`GettingStarted` appears on the incidents page while a workspace has no incidents: upload, describe, optional
time and area, read the findings. "See a sample investigation" shows a fixed, invented example
(`sampleInvestigation.ts`), labelled as an example, rendered by the same component as real findings. It makes
no request and stores nothing, so it cannot mix with a workspace's data. The incident form gained an optional
"Which part is affected?" (added to the description so it guides the search) and clearer placeholder text. The
findings page lists optional questions when the description is too broad.

## Defects fixed

| Defect | Fix |
|---|---|
| Empty bullets under "Why this was chosen" | Reasons are trimmed and filtered; the section is not drawn when none remain (the server also stopped sending empty ones). |
| Text cut off mid-message | A shortened message says so ("longer than shown; open the log file"); incident descriptions clamp at three lines and show in full on hover and on the incident page. |
| "Show these entries" did nothing visible | It scrolls the entries table into view (respecting reduced motion), moves focus to its heading, and an active-filter line names the message group and its count, with "Show all entries". |
| Successful requests listed as recurring problems | `GET /logs/{id}/clusters` defaults to `scope=problems`: only failures and slowdowns that happened more than once. "Also show N routine or one-off message groups" shows the rest. |
| Normal activity ranked above errors | Failures first, then slowdowns, then by count. |
| A single occurrence called recurring | Needs at least two; one-off groups are marked "happened once" and only appear under `scope=all`. |
| Variable identifiers in representative messages | Each group shows its normalised pattern (`GET /api/orders/<ID> 500`). |
| Gateway access lines without a service | Shown as "web or gateway access log (inferred from the line, not recorded)"; a service that came from the file shows without that note. |
| Strong log match next to an "insufficient evidence" warning | Runbook availability and log strength are reported separately (`docs/rag.md`). |
| Active filter indicators | The recurring-message filter says what it is; the filter bar's own filters are unchanged. |

## Not done

- The raw entries table still shows stored text, not pseudonyms (`docs/privacy.md`).
- No automated accessibility audit was run; keyboard focus order, labels and the dialog were checked by hand
  and by the existing focus-visibility browser test. The dialog traps no focus beyond its own autofocus and
  has no Escape handler (Escape would leave the page unusable behind it).
- Phone width: a browser test asserts that sign-in and create-account do not scroll sideways at 390 px, and the
  existing overflow test covers the other screens down to 320 px (it caught a long button label on the recurring
  problems list, now wrapped). No real device was used.
