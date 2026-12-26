# How LogLens finds log evidence for an incident

Milestone 1 added three things: messages are grouped when a log is stored,
incidents are matched to the groups that fit them, and the result is shown on the
incident page with its limits stated. This page explains how each part works and
why, so it can be maintained without the people who wrote it.

> **Status of the numbers in this page.** Figures quoted here (timings, precision, recall, merge counts) were
> measured on earlier versions of the code. Some behaviour changed afterwards in the Milestone 2 acceptance run; the
> list is at the end of `docs/evaluation.md` ("Changes made after the numbers above were measured"). The frozen
> benchmark sets were not rescored, so treat these figures as historical, not as measurements of the current code.

Contents: [data flow](#data-flow) · [grouping](#1-grouping-messages-clusteringpy) ·
[correlation ids](#2-request-trace-and-correlation-ids) ·
[database changes](#3-database-changes-and-historical-rows) ·
[matching](#4-matching-an-incident-to-logs-investigationpy) ·
[API](#5-api-changes) · [security](#6-security-and-privacy) ·
[limits](#7-known-limitations) · [tried and rejected](#8-tried-and-rejected)

## Data flow

```
upload  -> log_parsing (parse, redact)  -> clustering.template_of / correlation_id
        -> log_entries (template_hash, correlation_id stored with each row)

incident page -> GET /incidents/{id}/evidence ----\
ask a question -> POST /incidents/{id}/ask --------+-> investigation.investigate()  (once per request)
                                                          |
   1 understand the incident: terms, services named, time window (a hypothesis)
   2 scan templates in the workspace (one index-only query) + old rows by exact message
   3 score each template: text, time, service, novelty, severity (+ related ids)
   4 pick representative entries, follow request/trace ids to related templates
   5 strength (strong / partial / none) and what is missing
                                                          |
   rag.select_log_evidence: the same budget, redaction and injection guard the model sees
```

`/evidence` never calls a model. `/ask` calls `investigate` once and builds the
prompt from the same result, so the two cannot disagree and the retrieval is
not repeated. The page shows evidence immediately; the model's answer is
optional and slow.

## 1. Grouping messages (`clustering.py`)

A **template** is a message with the parts that change replaced by
placeholders. A **cluster** is the entries that share a template; it is just a
`GROUP BY template_hash`. Nothing else is stored, so there is no cluster state
to repair.

What the normaliser keeps matters more than what it masks. Masking too little
splits one problem into many; masking too much merges different problems.

| Kept (changes the meaning) | Masked (changes per occurrence) |
|---|---|
| HTTP status codes and numbers after "status", "code", "returned", "errno", "signal", "exit code" | durations, sizes, percentages, versions |
| error codes (ORA-00060, SQLSTATE[40001]) | timestamps, UUIDs, hex ids, IPv4 addresses, e-mail addresses |
| exception types, operation names, every ordinary word | ids with a known prefix (ORD-123, user42), values of `*_id=` pairs |
| a stack trace's final exception type | path segments with digits, other bare numbers |

Trailing `request_id=... trace_id=...` pairs are dropped from the template: they
say which request it was, not what happened, and some lines of the same kind
carry them while others do not (found on the development set, where it was the
largest cause of one problem splitting in two).

**Versioning.** Every stored hash is `v<TEMPLATE_VERSION>:` plus 16 hex
characters. A change to any rule that can change a template must bump
`TEMPLATE_VERSION`. Rows of different versions never share a hash, so a mixed
database shows old rows as separate groups instead of silently merging groups
built by different rules. `scripts/backfill_log_templates.py` brings old rows to
the current version. The version is not yet bumped because nothing has been
released.

**Hashing and collisions.** The hash is the first 64 bits of SHA-256 of the
template (deterministic, no per-process seed). Two different templates in one
workspace collide with probability about 10^-7 at a million distinct templates.
Ingestion counts collisions it sees within one file and records the count in
`ingest_stats["templates"]`; a collision across files is not detected. If one
happened, two kinds of message would appear as one group. The example message
and the entries behind it would show it. This was judged not worth a second
column or a templates table.

**Why a regex normaliser and not Drain, TF-IDF or embeddings.** See
[tried and rejected](#8-tried-and-rejected) and `docs/evaluation.md`.

## 2. Request, trace and correlation ids

`clustering.correlation_id(raw)` stores at most one id per entry, as
`"<kind>:<value>"` with kind `trace`, `corr` or `req`. Precedence is
trace > correlation > request.

Rules and why:

- The kind is part of the value, so a request id never equals a trace id even
  if the text matches. Ids are not interchangeable across kinds.
- A value must be 8–128 characters of `[A-Za-z0-9._-]`, contain a digit and at
  least three distinct characters, and not be a placeholder word. This rejects
  `-`, `null`, `none`, and `[REDACTED:...]` markers, so redaction is preserved.
- A W3C `traceparent` header yields its trace-id field.
- The id is read from the redacted raw line, never from anything unredacted.

Not globally unique, so the engine never trusts an id alone. When following an
id it (1) stays inside the incident's workspace, (2) only accepts entries within
10 minutes of the representative entry, and (3) ignores an id found on more than
30 entries, such as a constant `healthcheck-0001`. Ids are ignored, not
trusted, whenever those checks fail.

**Limitation.** One column holds one id. An entry that carries both a request id
and a trace id keeps the trace id, so it cannot be linked to another entry that
only has the request id, and the same value under two kinds is never linked.
If private-beta use shows this matters, the smallest fix is a side table
`(workspace_id, entry_id, kind, value)`; it was not built because the
single-column design handles the common case (one id per line) and keeps
ingestion and migration simple.

## 3. Database changes and historical rows

Migration `0004_log_templates` (down revision `0003_log_ingestion`):

- `log_entries.template_hash` `VARCHAR(24)` NULL
- `log_entries.correlation_id` `VARCHAR(140)` NULL
- `ix_log_entries_workspace_template (workspace_id, template_hash, level, timestamp, id)`
- `ix_log_entries_workspace_correlation (workspace_id, correlation_id)`

Plain `ADD COLUMN`, so SQLite does not rebuild the table and the workspace
triggers survive. It does **not** read or rewrite existing rows. Verified on
SQLite and PostgreSQL 16: upgrade, repeat upgrade, downgrade, upgrade again
(`tests/test_templates_migration.py`).

The template index is wider than a template index needs to be so that the
evidence scan reads the index alone. Measured on 100,000 entries, the scan went
from about 700 ms to about 250 ms with it; see `docs/benchmarks/`. It also
serves lookups by template, so it replaces rather than adds to a narrow index.

**Historical rows.** Rows stored before this migration have NULL columns. They
are not excluded: the scan reads them by exact message (the old behaviour),
matching the incident's words, window or services, and labels the result
`analysed: false`, with "counted by exact message" shown in the UI. They get
real templates when `scripts/backfill_log_templates.py` is run. The script
requires an explicit `--database-url`, is a dry run unless `--apply` is given,
touches only the two new columns, is idempotent, works in keyset-paginated
batches (`--batch-size`, `--max-rows`) and can be limited to one workspace.
Nothing runs it automatically. It was tested only on temporary databases; it
was never pointed at an existing database.

## 4. Matching an incident to logs (`investigation.py`)

**Understanding the incident.** Search terms come from the question, title and
description, minus common English filler. Services are the workspace's own
`service` values; one counts as mentioned only when named as a whole word. The
time window comes from the incident's `started_at`, or an ISO time written in
the text, and covers 30 minutes before to 90 minutes after (or to the recorded
resolution + 10 minutes). **The window is a hypothesis** (`is_hypothesis: true`
in the response), people record when they noticed, not when it began. Without a
start time there is no window and the response says so.

**Scanning.** One grouped query over the template index for analysed rows, and
one bounded query for old rows. Work is bounded by the number of distinct
templates (cap 5,000 per request, reported when hit), not by entries. Memory
stays small: the largest measured peak was well under 1 MB.

**Everyday wording.** A small list (`SYMPTOMS`, 12 entries) maps how people
describe a problem to words logs use: "freezing", "slow" -> timeout, latency,
slow; "cannot log in" -> login, auth, password, 401; "stopped working" ->
unavailable, 502/503, failed; "after an update" -> deploy, release; and so on.
The added words count half as much as words the person wrote
(`SYMPTOM_WEIGHT`), are listed on each item as `symptom_terms`, and the reason
says "uses wording often seen with ... a guess from how it was described". A
mapping is a guess about wording, never a diagnosis. When a match rests only on
this list, the response adds "The description is general ..." to `missing`. No
technical terms, times or service names are required, but they help.

**Scoring.** Each template gets signals in [0,1] and a weighted sum:

| signal | weight | meaning |
|---|---|---|
| text | 0.40 | rare-weighted share of the description's terms found in the template's example message |
| temporal | 0.25 | share of the template's occurrences inside the window |
| service | 0.10 | one of its entries comes from a service named in the incident |
| novelty | 0.10 | first seen inside the window |
| severity | 0.05 | small, so a relevant INFO is not buried by unrelated errors |
| related | 0.10 | seen under the same request/trace id as another top item |

Text score: each term weighs `ln((1+G)/(1+df)) + 1` (G templates in the
workspace, df containing the term). A message's score is the weight it matches
divided by the weight of the five heaviest matchable terms (floored so tiny
workspaces are not penalised). One matched generic word therefore cannot look
like a full match. The earlier formula saturated, so a single shared word scored
about 0.9; that was the main cause of the weak first release (see
`docs/evaluation.md`).

Time and novelty are multiplied by `0.5 + 0.5 * text` (`GATE_BASE`): being in
the window is corroboration, not evidence, because incidents overlap in time. A
named service no longer opens this gate; a service plus window alone produced
unrelated items. **Scores rank candidates against each other. They are not
probabilities.** The weights were set by judgement; a small grid did not
generalise, so the defaults were kept.

**Representatives.** The entries shown for a template are chosen from a bounded
sample: first one from a named service, then one inside the window, then the one
closest to the window's start. The earliest entry is chosen only when nothing
else separates them. Per-template counts are workspace-wide; the number inside
the window is reported separately.

**Strength.** `strong` (best score at least 0.60), `partial` (0.20), `none`.
This describes how well the logs match the description, not how likely a cause
is. Without a start time the highest possible score is 0.55 (text 0.40, service
0.10, severity 0.05), so a result can be at most `partial`. That is intended: the
logs cannot be narrowed to a period. The thresholds were chosen by judgement.
Strength describes the match, not whether one cause is the only one; competing
explanations are reported separately (next section).

**Diversity.** There is no diversity rule beyond grouping: identical problems
are one item, and the same message in several files is merged into one item
that lists the files. A cap that spread results across services was considered
and rejected because it would push down a second relevant message from the same
service.

**What is reported as missing.** No start time; no service named; few concrete
words; entries stored before grouping; the 5,000-template cap reached; nothing
matched well enough. These come from the same data the engine used, not from the
model.

**Reading the evidence (`assessment`).** `_assess` turns the evidence into
parts a person can read: `observations` (what the logs show, with counts, passed
through the same injection guard as everything else), `explanations`
(hypotheses from eight plain rules: connection limits, cache, upstream
service, memory, authentication, change/deploy, certificate, disk; each says
which items support it and what to check), `competing` (more than one
explanation is supported by items in the suspected period), `conflicts`
(for example a service the person named has no warnings or errors in the
window), and `next_steps`. These are hypotheses with checks, not findings. A
hypothesis is never labelled likely or certain, and no single cause is forced.
Missing information stays in `missing`. The rules are short and illustrative;
they will not cover every system, and an unlisted failure simply yields no
explanation card.

## 5. API changes

New:

- `GET /incidents/{id}/evidence`: the engine's result without a model. Any
  member of the workspace may read it, as they may read logs.
  Returns `{incident_id, investigation: {strength, window, services_mentioned,
  services_in_evidence, earliest_sign, missing, scanned, note, assessment},
  log_evidence}`; each evidence item may carry `symptom_terms`.
- `GET /logs/{id}/clusters?level=&limit=`: recurring messages of one file.
- `GET /logs/{id}/entries?template=`: only one group's entries.
- `POST /incidents` accepts optional `started_at` (rejected if more than a day
  in the future or before 2000); incidents return `started_at`.

Changed (compatible):

- `POST /incidents/{id}/ask`: `historical_log_patterns` keeps its name and
  fields and gains `reasons`, `window_occurrences`, `first_timestamp`,
  `services`, `analysed`, `related_via`, `representatives`. A new
  `investigation` object carries the summary. The brief proposed replacing the
  old list with a new `log_evidence` field; every consumer (frontend types,
  `AiAnswer`, 20+ tests) reads the old name, so the list was enriched in place,
  and `/evidence` uses the name `log_evidence`. Rename later if it bothers
  anyone; both lists are produced by the same function.
- The prompt asks for four parts (what the evidence shows, hypotheses, what to
  check, what is unknown) and tells the model the strength rating and that it is
  not a likelihood of any cause.
- The log summary still returns `top_message_clusters` (exact counts) for
  existing clients; the page no longer shows it.

## 6. Security and privacy

Preserved: every query filters by `workspace_id`; the incident is loaded from the
caller's workspace; model output is checked as before; access is re-checked
after the model answers.

Checked by tests (`tests/test_investigation.py`):

- A second workspace with identical messages and identical request ids
  contributes nothing to the first workspace's evidence or counts.
- A template identifier from another workspace matches only the caller's own
  entries (it is derived from text, so the same text has the same identifier).
- Other workspaces' incidents and documents return 404; no login returns 401.
- Secrets do not appear in evidence, cluster examples, or any field.
- Text aimed at an AI is withheld from the message and from every representative
  entry the page can show.
- The identifier filter accepts only the `v<N>:<16 hex>` shape.

Not done / not true:

- Prompt injection is not "prevented". `docs/rag.md` and
  `scripts/probe_prompt_injection.py` report measured outcomes against a local
  model; this milestone adds no new claim.
- **E-mail addresses and IP addresses are not redacted** by the existing
  redaction (only credentials are). Templates mask them, but the example
  messages and entries still show them. Correlation ids now reject values that
  look like an IP address or the local part of an e-mail (a defect found in this
  pass: `req:192.168.x.x` and `trace:alice.smith` were being stored). Template
  hashes are one-way and contain no message text. Before any external beta:
  redact or mask e-mail and IP addresses (and usernames) at ingestion or
  display, decide retention, and review what is sent to a hosted model. Not
  done here; no full privacy redesign was attempted.

## 7. Known limitations

- Plain-word differences split a group: "user alice failed" and "user bob
  failed" are different templates, as are carrier names. The normaliser cannot
  know a word is an identifier.
- One correlation id per entry (above).
- Template hash collisions across files are not detected.
- The symptom list and explanation rules are small and hand-written; real systems will need more, learned from use.
- Windows from `started_at` are a guess about when it began; a wrong time
  hides the right evidence and shows the wrong.
- Scans read every template in the workspace each request. Measured costs are in
  `docs/benchmarks/`; at several million entries a cached summary would be
  needed.
- Evidence for `/ask` and `/evidence` is computed separately; the two pages do
  not share a cache.
- Backfill has been tested only on temporary databases. Ingestion cost: measured +25% to +27% at 10k and 100k entries on SQLite (4.93 to 6.28 s; 42.1 to 52.8 s); on PostgreSQL 100k the difference (21.8 s without, 19.5 s with) was within run-to-run noise. Template cost alone is about 65-75 microseconds per entry. These are synthetic, single-machine measurements; user impact is not measured.

## 8. Tried and rejected

- **Only expanding everyday wording when direct matches are weak**: worse on
  vague and nontechnical descriptions than always expanding; reverted.
- **Dropping items scoring under 60% of the best**: lower precision and recall
  on development data; removed.

- **Drain-style template mining** (`evaluation/drain_lite.py`): lower recall than
  the regex normaliser and merged different messages on the development set
  (143 of 10,000 entries wrongly merged, recall 0.70 vs 0.99). More complex, so
  not adopted.
- **TF-IDF / sentence-embedding clustering**: not built. The template method is
  near the ceiling of what the data can show, and similarity clustering costs
  quadratic work and adds a model. Deferred, not disproved.
- **A templates table / stored cluster rows**: one more thing to keep in step
  with entries; `GROUP BY` on an index is fast enough (`docs/benchmarks/`).
- **Tuning the ranking weights** on 12 incidents: best development setting did
  worse than the defaults on a second development set; not adopted.
- **Treating the largest burst as the incident**: not done; bursts are a signal
  only through novelty inside the window.

---

# Second cycle: the investigation pipeline (reliability pass)

The first engine ranked groups of log messages by a blend of words, time, service, novelty and severity. Manual
testing on a realistic database found eight defects (listed in `docs/evaluation.md`). The cause was shared: the
engine treated every log line the same kind of evidence, so a certificate notice, a routine request, a
planted instruction and a failing database all competed on word overlap and level. The pipeline now has
stages, and each stage can say "not enough".

## The stages

1. **Interpret the report.** The description is read for words, for service names, for a time, and for
   everyday symptom wording ("the pay button spins" suggests timeout, payment, card). Symptom words are
   guesses and count half as much as words the person wrote; the response names them as guesses.
   Optionally a semantic score is blended in (below).
2. **Classify each message group by condition** (`condition_of`): `failure`, `degradation`, `advisory`,
   `change` or `normal`. A message that says a certificate *will expire in 57 days* is an advisory; one that
   says it *has expired* is a failure. Advisories are shown only if the report is about them; normal activity is
   shown only if the report quotes it closely.
3. **Take instructions out.** A group whose text addresses an AI assistant is removed from the ranking and from
   what the model sees. It is reported separately as a security notice, without its wording.
4. **Retrieve candidates** that match the report and are a failure, slowdown, notice or change. When a time is
   known, a group must also stand out inside the window (its rate in the window against its rate elsewhere,
   `_burst`), unless the report quotes it. This is what stops a failure that has happened constantly for weeks
   from being presented as the start of today's problem.
5. **Expand** (`_expand`). From the best matches that recur at least three times in the window, find other
   failures that began within a short interval of the earliest one. A candidate is added only if it is linked to
   a seed by what it says: its text names the component the seed comes from, or it comes from a component the
   seed's text names and shares a topic or word with it, or it is a recurring failure in the same service. Being
   close in time alone never qualifies it. Each addition carries a `relationship`:
   `observed` (shared request, trace or correlation id), `inferred` (reasoned from wording) or `co-occurring`
   (same place and time; the response says this alone does not show a relation).
6. **Group and rank explanations** (`_support`, `_diversify`). Items are given a category (connections, cache,
   database down, upstream, memory, authentication, change, TLS, disk). An explanation's support is the sum of
   its three strongest items, raised a little for each extra service that corroborates it. A repeated
   (category, service) pair is discounted so one noisy service does not fill the list; nothing unrelated is added
   to cover another service. A fixed number of items or services is never forced: fewer relevant items is the
   right answer when that is what the logs hold.
7. **Weigh against, not only for.** An explanation loses half its support when the component it blames logged
   nothing wrong in the window (for example "the database is down" while `orders-db` logged only routine
   queries). A report that names a service that is quiet in the window gets a conflict, and a question.
8. **Say what is missing and ask.** `follow_up_questions` (at most three, all optional) ask about what a person
   can observe: what they see, when it started, which part. `missing` lists what would improve the result.

## Time

The response separates five things that used to be one:

| Field | Meaning |
|---|---|
| `reported_start` | What the person said (`started_at`). |
| `search_window` | A guess around it (30 minutes before to 45 after, or until resolved). Marked as a hypothesis. |
| `earliest_relevant_event` | The first related entry seen anywhere in the logs. |
| `inferred_onset` | The first time a related group stood out inside the window. |
| `history_outside_window` | Matching entries that happened outside the window, so a long-running problem is not mistaken for a new one. |

The window's "after" side was cut from 90 to 45 minutes: with 90, a neighbouring incident was routinely
inside the window (no change was seen on the first development set between 30 and 45).

## Semantic retrieval

`semantic.py`, on by default (`SEMANTIC_RETRIEVAL=false` turns it off; it also turns itself off for a request if the model cannot be loaded). It embeds the report and the candidate groups with
the sentence-embedding model the application already loads for runbooks, and blends `1 - (1 - lexical)(1 - 0.7
meaning)`. Embeddings are cached per workspace in memory (bounded). It improves recall for nontechnical wording
and costs startup memory and first-request latency; the measurements are in `docs/evaluation.md`. It is a second
signal, never a reason on its own: a candidate must still be a failure, a slowdown, a notice or a change.

## Approaches considered and rejected

| Approach | Why not |
|---|---|
| Always show five items | Fills the list with unrelated evidence when the incident is small; the abstention cases showed 5 items every time. |
| Expand to everything that began at the same time | Admitted decoys from neighbouring incidents; a component link is required. |
| Rank by severity alone | Fatal errors from unrelated jobs outranked the cause (kept as a baseline: 0 precision). |
| Infer cause from time or similarity | Neither shows causation; relationships are labelled observed, inferred or co-occurring, and explanations are hypotheses. |
| A graph database, a vector service or an agent framework | Not needed at this size and each is a significant new dependency; excluded by the approved plan. |
| A relative score cut-off | Tried in the first cycle; it dropped true but weaker items (see `docs/evaluation.md`). |
| Hard-coding the manual examples | Would pass the manual tests and fail everything else; the benchmark and the hand-written cases use different words and shapes. |

## Known limits of this pass

- With a description that shares no words with the logs, the best matches can be weak symptom guesses, which
  are not allowed to seed an expansion. `tests/test_manual_defects.py` holds one such case as a strict xfail.
- When no time is given, the burst test cannot run, so a long-running background failure is harder to tell
  from today's.
- Abstention is imperfect: on the development sets about half of the "nothing relevant" cases still showed a
  weak item or two (numbers in `docs/evaluation.md`).
- The category and component vocabulary is English and covers common infrastructure terms; an unusual domain
  falls back to words and time only.
