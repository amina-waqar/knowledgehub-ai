"""
For migrations that rebuild a table on SQLite (Alembic batch mode).

The log entry triggers name both `documents` and `log_entries`, so rebuilding
either table fails while they exist. Wrap the rebuild:

    from migrations.sqlite_triggers import sqlite_triggers_suspended

    def upgrade() -> None:
        with sqlite_triggers_suspended(op):
            with op.batch_alter_table("documents") as batch:
                ...

It recreates exactly the triggers the database had, so it holds no copy of
their SQL and never needs updating. A migration that changes a trigger should
drop and create it outside this block.

If the rebuild raises, the triggers are not recreated. The app then refuses to
start; see docs/sqlite-migrations.md. On other databases this does nothing.
"""
from contextlib import contextmanager

import sqlalchemy as sa


@contextmanager
def sqlite_triggers_suspended(op):
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        yield
        return
    triggers = bind.execute(sa.text("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' ORDER BY name")).all()
    for name, _ in triggers:
        bind.exec_driver_sql(f'DROP TRIGGER "{name}"')
    yield
    for _, statement in triggers:
        bind.exec_driver_sql(statement)
