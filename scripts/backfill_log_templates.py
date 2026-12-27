"""
Fill template_hash and correlation_id for log entries stored before migration
0004 (or by an older template version).

    python scripts/backfill_log_templates.py --database-url sqlite:///path/to/copy.db
    python scripts/backfill_log_templates.py --database-url ... --apply
    python scripts/backfill_log_templates.py --database-url ... --apply --workspace-id 3 --max-rows 50000

Deliberately explicit:
  * It never reads DATABASE_URL: the database must be named on the command line.
  * It does nothing but report unless --apply is given.
  * It writes only template_hash and correlation_id, and only on rows where
    template_hash is missing or from another template version. Messages, raw
    lines, levels and timestamps are never touched.
  * It is idempotent: a second run finds nothing to do.
  * It is bounded: rows are read and written --batch-size at a time in id order,
    and --max-rows stops a run early. Run it again to continue.
  * Rows stored before ingestion redaction existed (parse_status 'legacy') are
    redacted first, so no value that would have been masked is ever read.
Back up the database first (docs/sqlite-migrations.md).
"""
import argparse
import os
import sys

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import clustering  # noqa: E402
from log_parsing import redact_text  # noqa: E402


def analyse(message, raw, parse_status):
    if parse_status == "legacy":
        message = redact_text(message or "")[0]
        raw = redact_text(raw or "")[0]
    return clustering.template_hash(message or ""), clustering.correlation_id(raw)


def run(url, apply=False, workspace_id=None, batch_size=2000, max_rows=None, out=print):
    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite" and parsed.database not in (None, ":memory:") and not os.path.exists(parsed.database):
        raise SystemExit(f"{parsed.database} does not exist; refusing to create an empty database.")
    engine = create_engine(url)
    try:
        columns = {c["name"] for c in inspect(engine).get_columns("log_entries")}
        if not {"template_hash", "correlation_id"} <= columns:
            raise SystemExit("log_entries has no template_hash and correlation_id columns. Run migration 0004 first (python migrate.py).")

        scope = "AND workspace_id = :workspace_id" if workspace_id is not None else ""
        stale = f"(template_hash IS NULL OR template_hash NOT LIKE :prefix) {scope}"
        params = {"prefix": clustering.HASH_PREFIX + "%", **({"workspace_id": workspace_id} if workspace_id is not None else {})}
        with engine.connect() as connection:
            pending = connection.execute(text(f"SELECT count(*) FROM log_entries WHERE {stale}"), params).scalar()
        out(f"{pending} entries need a template (version {clustering.TEMPLATE_VERSION})"
            + (f" in workspace {workspace_id}" if workspace_id is not None else ""))
        if not apply:
            out("Dry run: nothing was changed. Add --apply to write.")
            return {"pending": pending, "updated": 0}

        updated, last = 0, 0
        while max_rows is None or updated < max_rows:
            take = batch_size if max_rows is None else min(batch_size, max_rows - updated)
            with engine.begin() as connection:
                batch = connection.execute(
                    text(f"SELECT id, message, raw, parse_status FROM log_entries WHERE id > :last AND {stale} ORDER BY id LIMIT :take"),
                    {**params, "last": last, "take": take},
                ).all()
                if not batch:
                    break
                changes = []
                for row in batch:
                    digest, correlation = analyse(row.message, row.raw, row.parse_status)
                    changes.append({"id": row.id, "digest": digest, "correlation": correlation})
                connection.execute(
                    text("UPDATE log_entries SET template_hash = :digest, correlation_id = :correlation WHERE id = :id"), changes
                )
            last = batch[-1].id
            updated += len(batch)
            out(f"  updated {updated} so far")
        out(f"Done: {updated} entries updated.")
        return {"pending": pending, "updated": updated}
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--apply", action="store_true", help="write the changes (default: report only)")
    parser.add_argument("--workspace-id", type=int)
    parser.add_argument("--batch-size", type=int, default=2000)
    parser.add_argument("--max-rows", type=int)
    args = parser.parse_args()
    run(args.database_url, args.apply, args.workspace_id, args.batch_size, args.max_rows)


if __name__ == "__main__":
    main()
