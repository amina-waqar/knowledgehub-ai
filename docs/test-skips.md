# Skipped tests

With `TEST_POSTGRES_URL` set, the suite skips five tests. All five are the
PostgreSQL variant of a test about something only SQLite does.

| Test (tests/) | Skips | Reason given |
|---|---:|---|
| `test_logs_api.py::test_sqlite_reads_only_the_documents_own_entries[postgres-…]`, one per path: entries with `level`, entries with `start`, summary, document list | 4 | "PostgreSQL chooses its plans from table statistics." |
| `test_upload_errors.py::test_real_sqlite_lock_contention_outside_uploads_is_a_503[postgres]` | 1 | "SQLite's single write lock" |

**The four plan tests** read SQLite's `EXPLAIN QUERY PLAN` to check an index
choice. The hint they guard is only added to SQLite queries, and PostgreSQL's
plans depend on table statistics, so there is nothing stable to assert. The
behaviour of those four requests (results, filters, access control) is tested on
PostgreSQL by the other tests in the same file.

**The lock test** makes another session hold SQLite's one database-wide write
lock and checks that creating an incident answers `503` without leaking SQL.
PostgreSQL has no such lock: the same insert would not block. The PostgreSQL
lock-timeout path is covered separately, by
`test_delete_gives_up_with_a_503_while_the_workspace_is_locked` and the upload
lock tests, and the error handler itself is tested with simulated errors.

None of the five hides a known failure or an untested security rule.

## Without PostgreSQL

If `TEST_POSTGRES_URL` is not set, every `[postgres]` variant is also skipped
(well over a hundred tests), including `test_rag_pgvector.py`. **A run like that
says nothing about PostgreSQL.** To include it, use a disposable database, which
the tests wipe:

```powershell
docker run -d --rm --name loglens-pgtest -p 127.0.0.1:55439:5432 -e POSTGRES_USER=t -e POSTGRES_PASSWORD=t -e POSTGRES_DB=loglens_test pgvector/pgvector:pg16
docker exec loglens-pgtest psql -U t -d loglens_test -c "create extension if not exists vector"
$env:TEST_POSTGRES_URL = "postgresql+psycopg://t:t@127.0.0.1:55439/loglens_test"
venv\Scripts\python.exe -m pytest -rs
docker stop loglens-pgtest
```
