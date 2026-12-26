# SQLite migrations: backup and recovery

PostgreSQL runs a migration in one transaction. SQLite, as configured here, does
not: a migration that fails part-way can leave the schema half changed while the
recorded revision stays the same.

Nothing in the app repairs or deletes data on its own. Every step below is manual.

## Before migrating

1. Stop the app.
2. Copy the database file, for example:
   `Copy-Item policy_assistant.db policy_assistant.before-0003.db`
3. Run `python migrate.py`.

## Signs of a partial migration

- `migrate.py` failed, and running it again reports `duplicate column name` or
  `table _alembic_tmp_... already exists`.
- The app refuses to start with `missing required triggers`.
- There is a table whose name starts with `_alembic_tmp_`.

## Recovery

**With a backup (preferred):** keep the damaged file under another name for
inspection, put the backup in its place, fix the cause of the failure (disk
space, a second process holding the file) and migrate again.

**Without a backup:** work on a copy, never the only file.

- Do **not** drop a `_alembic_tmp_...` table before checking the real one. If the
  failure came between dropping the old table and renaming the new one, the
  temporary table holds the only copy of the rows.
- Compare row counts between the two, and recover the rows before removing
  anything.

## Only triggers are missing

This applies when `python migrate.py` reports the database is at the latest
revision, the schema is complete, and the app still refuses to start.

First check the data. Both queries must return 0:

```sql
SELECT count(*) FROM log_entries e
WHERE NOT EXISTS (SELECT 1 FROM documents d WHERE d.id = e.document_id);

SELECT count(*) FROM log_entries e JOIN documents d ON d.id = e.document_id
WHERE e.workspace_id <> d.workspace_id;
```

A non-zero result means entries are orphaned or in the wrong workspace. Review
them before going further; creating the triggers does not fix existing rows.

Then, with the app stopped, save this as a script in the project folder and run
it against your copy:

```python
import sqlite3
import models

database = sqlite3.connect("repaired-copy.db")
existing = {row[0] for row in database.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
for name, statement in models.WORKSPACE_SQLITE_TRIGGERS.items():
    if name not in existing:
        database.execute(statement)
        print("created", name)
database.commit()
```

## A database migrated by an earlier draft of 0003

`0003_log_ingestion` was revised before it was ever committed. A database that
ran the earlier draft already records `0003`, so Alembic will not run it again,
and it has only three of the eight triggers. The app refuses to start against it.

To replace such a test database, leave the old file alone and build a new one
under a new name by pointing `DATABASE_URL` at it:

```powershell
$env:DATABASE_URL = "sqlite:///./demo_v2.db"
python migrate.py
```

A new file starts empty. To carry data over, first copy a database that is still
at `0002_workspaces` (or older) to the new name, then migrate the copy.

## Writing a later migration

Rebuilding `documents` or `log_entries` (Alembic batch mode) fails while the
triggers exist. Wrap the rebuild in `sqlite_triggers_suspended`, from
`migrations/sqlite_triggers.py`.

## Downgrading 0003 loses data

Downgrade drops `original_filename`, `content_sha256`, `size_bytes`,
`ingest_stats`, `line_number`, `service`, `attributes`, `parse_status` and
`original_level`. Levels of entries stored before the upgrade are restored
exactly. Entries stored after it keep their normalised level only. Upgrading
again marks every entry `legacy`. Back up first if you may need any of this.

Downgrade is refused while any document has no stored file.

## 0004_log_templates

Adds `log_entries.template_hash`, `log_entries.correlation_id` and two indexes
with plain `ADD COLUMN`, so the SQLite table is not rebuilt and the workspace
triggers survive. Existing rows stay NULL until `scripts/backfill_log_templates.py`
is run explicitly (dry run by default; `--apply`; needs `--database-url`).
