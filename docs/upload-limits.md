# Uploads: limits, ownership and recovery

How `POST /admin/upload` protects the server, who owns what while an upload
runs, and how to tidy up after a crash. The settings are in `config.py`; every
one can be set as an environment variable.

## The path of an upload

1. **Declared size** (`request_limits.py`). A `Content-Length` over
   `MAX_UPLOAD_REQUEST_MB` gets a 413 before a byte is read. An invalid or
   conflicting one gets a 400.
2. **Admission.** At most `MAX_INFLIGHT_UPLOADS` uploads are in flight. More get
   `503` + `Retry-After` and code `upload_capacity` before anything is read.
   A slot is held from here until the *work has finished* (not merely until
   the response is sent), so a cancelled request cannot free a slot while its
   worker is still running.
3. **Authentication and authorisation, before the body.** The bearer token, the
   workspace (`X-Workspace-Id`), the role (owner or admin) and
   `UPLOADS_REQUIRE_GLOBAL_ADMIN` are checked (`upload_access.preflight`).
   A client that may not upload is answered with 401/403/404 and none of its
   body is read, parsed or written to disk.
4. **Body with limits.** The body is counted as it arrives (this catches chunked
   uploads and a `Content-Length` that understates the body), and it must keep
   arriving: `UPLOAD_BODY_IDLE_TIMEOUT_SECONDS` without a byte, or
   `UPLOAD_BODY_TOTAL_TIMEOUT_SECONDS` overall, ends the request with a 408.
   A slow client therefore cannot hold a slot indefinitely.
5. **Hand-off to a worker thread.** The endpoint checks the request again, then
   hands the work to a worker that owns it from then on (below).
6. **Ingestion gate.** `MAX_CONCURRENT_INGESTIONS` workers run at once;
   `MAX_QUEUED_INGESTIONS` more wait up to `INGEST_QUEUE_TIMEOUT_SECONDS`.
7. **Inside the transaction**, under the workspace lock: access is re-checked,
   then duplicate and quota checks, the inserts, a final access re-check, and
   the commit.

### Per process, not shared

The admission counter, the ingestion gate and the temp-file handling live in
the memory of one process. Run four uvicorn workers and the effective limits
are four times higher (`MAX_INFLIGHT_UPLOADS` per worker, and so on).
What *is* shared across processes is the database: the workspace lock
(`SELECT ... FOR NO KEY UPDATE` on PostgreSQL, `BEGIN IMMEDIATE` on SQLite), the
unique constraint on `(workspace_id, content_sha256)`, and therefore the
duplicate and quota guarantees. Size the per-process settings by dividing what
the machine can take (temp disk, memory, database connections) by the number of
workers. A shared limit would need an external store (for example Redis), which
this project does not use.

## Who owns what

Once the endpoint hands off, the worker thread owns, and releases itself:

| Resource | Created | Released |
|---|---|---|
| Database session | in the worker (`main.worker_session`) | in the worker: rolled back, then closed |
| Uploaded file | by Starlette | closed by the worker (the request is given a stand-in so FastAPI closing the form cannot close it) |
| Admission slot | by the middleware | by the worker, when the work ends |
| Ingestion slot | by the worker | by the worker |

If the request is cancelled (server shutdown, a proxy dropping it) the worker
carries on and either commits atomically or rolls back. If it fails after its
request has gone, the failure is logged safely and nothing is returned.

Temporary files: Starlette spools an upload to memory up to 1 MB and then to a
file in the temp directory. It closes that file itself only for two kinds of
error. `install_multipart_cleanup()` replaces its parser with one that closes
every spooled file on *any* error, including size and timeout rejections,
malformed bodies, disconnects and cancellation. Nothing depends on garbage
collection. If the process is killed outright, nothing can run; on Windows a
file can then be left in the temp directory (on Linux it is already unlinked).

## Membership changes during an upload

Access is checked four times: before the body is read, by the endpoint, right
after the workspace lock is taken, and just before the commit. So a user who
is removed or demoted while their upload waits in a queue (up to a minute or
so) is refused with 404/403 and nothing is stored.

A revocation that commits *after* the last check is treated as having happened
after the upload. On SQLite this cannot interleave at all: the ingestion holds
the database's single write lock, so the revocation waits until the upload is
over. On PostgreSQL the revocation can commit during the ingestion (it touches a
different row from the workspace lock); the check just before the commit narrows
the window to milliseconds. The alternative, locking the membership row for the
whole ingestion, would make revoking someone wait up to a minute behind a big
upload, which seemed the worse trade.

## Quotas and failed uploads

`MAX_DOCUMENTS_PER_WORKSPACE` counts every document except:

- **failed** ones, so failed uploads cannot use the quota up for good, and
- ones stuck in **processing** for more than `STALE_PROCESSING_MINUTES` (60),
  which means the process died mid-upload.

A document that is genuinely still processing does count, so concurrent
uploads cannot overshoot the limit. Nothing is deleted by this: failed and
abandoned rows stay in the table as history.

## Where uploaded files are kept

| Variable | Default | Meaning |
|---|---|---|
| `UPLOAD_DIR` | `uploaded_files` | Directory for runbook files. Log files are parsed into the database and not kept. |

- A relative path is resolved against the working directory, and is stored that
  way in the database. Start the server and `recover_uploads.py` from the same
  directory, or use an absolute path.
- Changing it does not move existing files. Documents uploaded before the change
  can still be deleted, but their files stay where they were, and
  `recover_uploads.py` no longer looks at them.
- Use one directory per database. `recover_uploads.py
  --remove-unreferenced-files` deletes files that the current database does not
  know about.
- Docker Compose mounts its volume at `/app/uploaded_files`. Setting
  `UPLOAD_DIR` elsewhere in a container stores files outside the volume, where
  they are lost when the container is replaced.

## Recovering after a crash

A crash between "document row created" and "upload finished" can leave a
runbook document in `processing` and its file in `UPLOAD_DIR`. The quota
already ignores it after an hour. To make its status say so, and optionally to
free the file, run by hand:

```
python recover_uploads.py                                  # report only
python recover_uploads.py --apply                          # mark abandoned documents failed
python recover_uploads.py --apply --remove-files           # ...and delete their files
python recover_uploads.py --apply --remove-unreferenced-files
```

It never deletes documents, log entries or chunks, never touches documents
that are processed, pending or already failed, deletes a document's file only
for a document it marked failed in that run and only inside the upload
directory, and deletes unreferenced files only when they are older than the
stale window. It works on the database in `DATABASE_URL` and the directory in `UPLOAD_DIR`
(`--upload-dir` overrides it); back the database up first if it matters. Log uploads cannot be left half-done: they are one transaction and
roll back completely.

## Error codes

Every error response has `detail` (for people) and `code` (for programs):

| Status | `code` | Meaning |
|---|---|---|
| 400 | `bad_content_length`, `client_disconnected` | malformed request |
| 401 / 403 / 404 | `not_authenticated`, `insufficient_role`, `admin_required`, `workspace_not_found` | not allowed |
| 408 | `request_timeout` | the body stopped arriving or took too long |
| 409 | `duplicate_file` (with `existing_document_id`) | the same file is already in this workspace |
| 409 | `document_quota_exceeded`, `entry_quota_exceeded` | a workspace limit |
| 413 | `request_too_large`, `file_too_large`, `too_many_lines` | too big |
| 422 | `not_text`, `empty_file`, `not_pdf`, `no_log_lines`, `no_text_content`, `invalid_title`, `invalid_service` | unusable file or metadata |
| 500 | `upload_failed`, `internal_error` | something broke; nothing about it is revealed |
| 503 | `busy`, `upload_capacity` (+ `Retry-After`) | try again shortly |

## What is logged

Failures are logged as a category, never as the driver's message: for a
constraint or encoding error that message can quote the failing row, which is
log content. A line looks like
`category=integrity_violation class=IntegrityError sqlstate=23502 constraint=ix_name at=log_ingestion.py:373`.
Only short identifier-like values (SQLSTATE, SQLite error name, constraint
name, OS errno) are included. SQL text, parameters, filenames and paths are
not. Any database error on any route is handled the same way: lock contention
becomes a 503 with `Retry-After`, anything else a generic 500.
