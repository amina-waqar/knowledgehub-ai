# Log API (Stage 3, Step 4)

All endpoints need `Authorization: Bearer <token>`. `X-Workspace-Id` picks the
workspace; without it the user's first workspace is used.

| Endpoint | Role | Purpose |
|---|---|---|
| `GET /logs/{id}/entries` | viewer+ | Entries of one log file, filtered and paged |
| `GET /logs/{id}/summary` | viewer+ | Totals for one log file |
| `GET /documents` | any member | Documents in the workspace (fields added) |
| `DELETE /documents/{id}` | owner or admin | Delete a log or runbook |

Common errors: `401` not signed in, `403` role too low, `404` missing **or in
another workspace** (deliberately identical), `422` bad parameter, `503` database
busy (retry after `Retry-After`).

## `GET /logs/{id}/entries`

| Parameter | Default | Meaning |
|---|---|---|
| `level` | all | `DEBUG INFO WARN ERROR FATAL UNKNOWN`, any case, repeatable |
| `service` | all | Exact service name, any case |
| `q` | none | Case-insensitive substring of the message, up to 200 characters. `%` and `_` are literal |
| `start`, `end` | none | Inclusive ISO timestamps; no zone means UTC. Entries without a timestamp are excluded when either is given |
| `include_unparsed` | `true` | `false` hides lines the parser did not recognise |
| `include_raw` | `false` | Add the stored raw text |
| `include_total` | `false` | Add `total`, the number of matches (costs one more query) |
| `limit` | 50 | 1 to 200 |
| `offset` | 0 | 0 to 10,000,000 |

```json
{
  "document_id": 1, "limit": 50, "offset": 0, "count": 1, "next_offset": null,
  "entries": [{
    "id": 2, "line_number": 2, "timestamp": "2024-06-01T10:05:00+00:00",
    "level": "ERROR", "original_level": "ERROR", "service": "checkout",
    "message": "payment gateway timeout password=[REDACTED:key_value]",
    "parse_status": "parsed", "attributes": null
  }]
}
```

Entries are in file order. **Page with `next_offset`, not `offset + limit`:** a
page stops early at about 1,000,000 characters of text, so it can hold fewer than
`limit` entries and still not be the last one. `400` if the document is not a log.

## `GET /logs/{id}/summary`

| Field | Meaning |
|---|---|
| `total_log_entries` | Entries in the file |
| `first_log_entry_at`, `last_log_entry_at` | Time range, or `null` |
| `level_counts` | `{level: count}` |
| `services` | `{service: count}`, the 50 most common (new) |
| `unparsed_count` | Lines the parser did not recognise (new) |
| `top_message_clusters` | Ten most frequent messages, each cut at 1,000 characters |
| `ingest_stats` | What ingestion recorded, `null` for older logs (new) |
| `document` | The file's own details: `id`, `title`, `status`, `uploaded_at` (UTC, with offset), `original_filename`, `size_bytes` (new in the Step 6 refinement) |

Change in behaviour: on SQLite the two timestamps now end in `+00:00`.

`document` comes from the same workspace-scoped lookup that authorises the
request, so it can only describe a log in the caller's workspace. The UI reads
it from here, which makes a log open identically from the document list and from
an investigation's evidence, with no second request.

## `GET /documents`

Adds `entry_count`, `original_filename` and `size_bytes`. `chunk_count` is
unchanged. Existing fields are unchanged.

Since Step 6 the response also has `can_manage`: whether this user may upload
and delete in this workspace. It is a hint for the UI; both endpoints still check.

## `DELETE /documents/{id}`

`204` with no body. Removes the document, its entries, its chunks and (runbooks)
its file. It cannot be undone. `409` with code `document_processing` while an
upload is still working on it. When `UPLOADS_REQUIRE_GLOBAL_ADMIN` is on, only
global admins who are also workspace owners or admins may delete.

## Request lifecycle

For `GET /logs/{id}/entries`:

1. `RequestSizeLimitMiddleware` (request_limits.py), then CORS.
2. FastAPI validates path and query types (`422`).
3. `get_database` opens one session for the request.
4. `get_current_user` (auth.py) checks the token and loads the user. **Query 1.**
5. `get_membership` (workspaces.py) resolves the workspace. **Query 2.**
6. `log_document` checks the role and that the document is in this workspace and
   is a log. **Query 3.**
7. The handler builds the filters and reads one page, `limit + 1` rows, 50 at a
   time. The extra row only answers "is there a next page?". **Query 4.**
8. Each row is redacted and measured, then the session closes.

`DELETE` differs after step 5: it ends that read transaction, takes the same
per-workspace lock uploads use, **checks access again** under the lock, deletes
children before the document in one transaction, commits, and only then removes
a runbook's file.

## Decisions and trade-offs

| Decision | Why | Cost |
|---|---|---|
| Offset paging (as planned) | Simple; matches page numbers | Deep pages read and skip everything before them |
| `next_offset` and `limit + 1` | No count query unless asked | Clients must not compute offsets themselves |
| Page size budget | 200 entries could reach several MB | Short pages are possible |
| `raw` off by default | It mostly repeats `message` | One more parameter to see it |
| Redact again on read | Logs stored before Stage 3 were never redacted | CPU on every response |
| Search masked text for old logs | SQL `LIKE` would let someone guess a masked secret one character at a time | Reads the whole old log per search |
| Bulk `DELETE` statements | The ORM cascade loads every entry into memory | Children must be listed in the handler |
| Entry counts from `ingest_stats` | No counting for new logs | Older logs are still counted with a query |
| SQLite index hint (`same_workspace`) | See below | One dialect-specific expression |

**The index hint.** Every log query filters by document *and* workspace (defense
in depth). SQLite keeps no table statistics here, so it chose a `(workspace_id,
…)` index and read every entry in the workspace. `+workspace_id` keeps the check
and stops SQLite using an index for it. PostgreSQL gets the plain comparison. A
test checks the SQLite query plans. No migration or new index was added.

## Performance baseline

```
python scripts/benchmark_logs_api.py [--plans] [--postgres-url <empty database>]
```

Method: seeded synthetic data (seed 1234), 305,000 rows, measured log of 100,000
entries, 30 requests per scenario after one warm-up, through the real app
in-process. Times exclude the network and web server, and cover one request at a
time. Windows laptop, 8 logical CPUs, Python 3.11.8, SQLite 3.43.1, PostgreSQL
16.15 in Docker.

| Scenario | SQLite p50 / p95 ms | PostgreSQL p50 / p95 ms | KB |
|---|---:|---:|---:|
| First page (50) | 18 / 27 | 38 / 45 | 12 |
| Middle page | 50 / 126 | 31 / 38 | 12 |
| Last page (offset 99,950) | 78 / 93 | 59 / 76 | 12 |
| 200 entries with raw | 45 / 53 | 70 / 84 | 75 |
| First page with total | 88 / 135 | 60 / 70 | 12 |
| `level=ERROR` | 22 / 26 | 37 / 47 | 12 |
| `level=FATAL` with total | 97 / 146 | 43 / 52 | 12 |
| `service` | 18 / 24 | 36 / 40 | 12 |
| One-hour time range | 52 / 64 | 44 / 69 | 12 |
| `q`, common text | 18 / 21 | 40 / 57 | 12 |
| `q`, no match | 130 / 167 | 53 / 98 | 0.1 |
| `q`, old log of 5,000, no match | 136 / 170 | 113 / 125 | 0.1 |
| Summary | 457 / 532 | 74 / 91 | 1 |
| Document list | 13 / 18 | 13 / 17 | 1 |
| Delete 25,000 entries (median) | 684 | 30 | |

Treat these as orders of magnitude: repeat runs on this machine differed by about
2x (SQLite summary 217 to 457 ms, first page 8 to 18 ms).

Before the index hint, SQLite measured 1,287 ms for the summary and 746 ms for
the document list (the latter with one old 5,000-entry log to count).

## Manual verification (PowerShell, scratch database)

From the project folder:

```powershell
$env:DATABASE_URL = "sqlite:///./manual_check.db"   # not your real database
venv\Scripts\python.exe migrate.py
venv\Scripts\python.exe -m uvicorn main:app --port 8765
```

In a second window:

```powershell
$api = "http://127.0.0.1:8765"
$body = @{ username = "check"; email = "check@example.com"; password = "manual-check-pass" } | ConvertTo-Json
Invoke-RestMethod "$api/auth/signup" -Method Post -ContentType application/json -Body $body
$token = (Invoke-RestMethod "$api/auth/login" -Method Post -ContentType application/json -Body $body).access_token
$h = @{ Authorization = "Bearer $token" }

@('2024-06-01T10:00:00Z INFO [checkout] request started',
  '2024-06-01T10:05:00Z ERROR [checkout] payment gateway timeout password=example-not-real',
  'garbage line') | Set-Content check.log -Encoding ascii
$id = (curl.exe -s -X POST "$api/admin/upload" -H "Authorization: Bearer $token" -F "title=Check" -F "file=@check.log" | ConvertFrom-Json).id

Invoke-RestMethod "$api/logs/$id/entries?level=error" -Headers $h | ConvertTo-Json -Depth 5   # one entry, password masked
Invoke-RestMethod "$api/logs/$id/summary" -Headers $h | ConvertTo-Json -Depth 5               # 3 entries, 1 unparsed
(Invoke-RestMethod "$api/documents" -Headers $h).documents                                    # entry_count 3
curl.exe -s -o NUL -w "%{http_code}`n" "$api/logs/$id/entries"                                # 401
curl.exe -s -o NUL -w "%{http_code}`n" -X DELETE "$api/documents/$id" -H "Authorization: Bearer $token"   # 204
curl.exe -s -o NUL -w "%{http_code}`n" "$api/logs/$id/summary" -H "Authorization: Bearer $token"          # 404
```

To check isolation, sign up a second user and request the first user's `$id`
before deleting it: every endpoint answers `404`. Afterwards stop the server,
delete `manual_check.db` and `check.log`, and close both windows.

## Limitations and security notes

- No rate limiting. A viewer can repeat the summary or a no-match search, which
  read the whole document each time (planned for Stage 6).
- Redaction is pattern-based and misses some secrets (see `log_parsing.py`).
- Old logs are masked on the way out only; their stored text is unchanged. The
  language model also gets the masked text (since Step 5, see `rag.md`).
- `GET /documents` does not mask titles of documents stored before Stage 3.
- Old logs: two messages that differ only by a secret merge in the summary only
  if both are among the ten most frequent stored messages.
- Case-insensitive search on SQLite covers ASCII letters only (old logs, searched
  in Python, are not limited this way).
- `GET /documents` still returns at most 200 documents, with no paging.
- Deletion leaves no audit record. Deleting a very large log holds the workspace
  lock (on SQLite, the database write lock) until it finishes.
- SQLite can give a new document the id of a deleted one. Access is still checked
  by workspace, but an old link within the same workspace could open the new file.
- The frontend uses these endpoints since Step 6 (see `frontend.md`).

## Recurring messages (Milestone 1)

- `GET /logs/{id}/clusters?level=&limit=`: groups of messages that differ only in
  numbers, ids or times, with count, first/last time, an example and a
  `template` identifier (`null` and `analysed: false` for rows stored before
  migration 0004).
- `GET /logs/{id}/entries?template=v1:<16 hex>`: the entries of one group.
- `POST /incidents` takes optional `started_at`.

Details: `docs/investigation.md`.
