"""
Latency and query-plan baseline for the log API, on seeded synthetic data.

    python scripts/benchmark_logs_api.py                  # temporary SQLite file
    python scripts/benchmark_logs_api.py --plans          # ... and print query plans
    python scripts/benchmark_logs_api.py --postgres-url postgresql+psycopg://...

It never uses DATABASE_URL or your own database: by default it makes a SQLite
file in a temporary directory and deletes it afterwards. --postgres-url must
point at an EMPTY, disposable database; it refuses one that has tables.

Data (with --entries N, default 100,000):
  workspace A: the measured log (N entries), four more logs of N/4 each, and a
               5,000-entry log stored the way pre-redaction logs were
  workspace B: one log of N entries, so the indexes hold other people's rows

Requests go through the real app in-process (middleware, authentication,
serialisation), so the times exclude only the network and the web server. Each
scenario gets one warm-up request and then --repeat timed ones.
"""
import argparse
import io
import json
import os
import platform
import random
import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEED = 1234
LEGACY_ENTRIES = 5_000

LEVELS = ["DEBUG", "INFO", "WARN", "ERROR", "FATAL"]
WEIGHTS = [15, 70, 10, 4.5, 0.5]
SERVICES = ["checkout", "payments-api", "cart", "nginx", "auth"]
MESSAGES = [
    "request completed in {n} ms", "payment gateway timeout for order {n}", "slow response from redis: {n} ms",
    "user {n} logged in", "connection pool usage at {n} percent", "cache miss for key item:{n}",
    "retrying upstream call, attempt {n}", "health check passed",
]


def synthetic_log(entries: int, seed: int) -> bytes:
    """JSON and plain-text lines, one entry each, five seconds apart."""
    chooser = random.Random(seed)
    moment = datetime(2024, 6, 1, tzinfo=timezone.utc)
    lines = []
    for _ in range(entries):
        moment += timedelta(seconds=5)
        stamp = moment.strftime("%Y-%m-%dT%H:%M:%SZ")
        level = chooser.choices(LEVELS, WEIGHTS)[0]
        service = chooser.choice(SERVICES)
        message = chooser.choice(MESSAGES).format(n=chooser.randrange(5000))
        if chooser.random() < 0.6:
            lines.append(json.dumps({
                "ts": stamp, "level": level, "service": service, "msg": message,
                "trace_id": f"{chooser.getrandbits(64):016x}", "duration_ms": chooser.randrange(2000),
            }))
        else:
            lines.append(f"{stamp} {level} [{service}] {message}")
    return ("\n".join(lines) + "\n").encode()


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(fraction * (len(ordered) - 1))))]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--entries", type=int, default=100_000)
    parser.add_argument("--repeat", type=int, default=30)
    parser.add_argument("--postgres-url")
    parser.add_argument("--plans", action="store_true")
    args = parser.parse_args()
    if not 1_000 <= args.entries <= 200_000:
        parser.error("--entries must be between 1,000 and 200,000")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        # Set before any app import; load_dotenv() does not override these.
        os.environ.update({
            "DATABASE_URL": args.postgres_url or f"sqlite:///{os.path.join(directory, 'bench.db')}",
            "SECRET_KEY": "benchmark-only-key", "USE_PGVECTOR": "false", "LLM_PROVIDER": "mock",
            "ENABLE_DEBUG_ENDPOINTS": "false", "BOOTSTRAP_ADMIN_USERNAME": "", "DEMO_USERNAME": "",
            "MAX_LOG_ENTRIES_PER_WORKSPACE": "2000000",
        })
        os.chdir(directory)  # main.py creates its upload folder relative to here
        sys.path.insert(0, ROOT)
        try:
            run(args)
        finally:
            os.chdir(ROOT)
            if "database" in sys.modules:
                sys.modules["database"].engine.dispose()
    return 0


def run(args) -> None:
    from fastapi.testclient import TestClient
    from sqlalchemy import event, inspect, text

    import log_ingestion
    import main
    import models
    from database import Base, SessionLocal, engine
    from workspaces import create_personal_workspace

    if inspect(engine).get_table_names():
        sys.exit("The database is not empty. Point --postgres-url at a disposable, empty one.")
    Base.metadata.create_all(engine)
    try:
        client = TestClient(main.app)
        with SessionLocal() as db:
            users = {}
            for name in ("alice", "bob"):
                user = models.User(username=name, email=f"{name}@example.com",
                                   hashed_password=main.get_password_hash("benchmark-password"))
                db.add(user)
                db.flush()
                create_personal_workspace(db, user)
                db.commit()
                users[name] = (user.id, user.memberships[0].workspace_id)

            def ingest(owner, entries, seed, title):
                user_id, workspace_id = users[owner]
                return log_ingestion.ingest_log(
                    db, file=io.BytesIO(synthetic_log(entries, seed)), workspace_id=workspace_id,
                    uploader_id=user_id, title=title, original_filename=f"{title}.log", service=None,
                )["id"]

            started = time.perf_counter()
            target = ingest("alice", args.entries, SEED, "target")
            target_seconds = time.perf_counter() - started
            extra = [ingest("alice", args.entries // 4, SEED + n, f"extra-{n}") for n in range(1, 5)]
            ingest("bob", args.entries, SEED + 10, "bob")

            legacy = models.Document(title="legacy", type="log", status="processed",
                                     uploader_id=users["alice"][0], workspace_id=users["alice"][1])
            db.add(legacy)
            db.flush()
            db.execute(models.LogEntry.__table__.insert(), [
                {"document_id": legacy.id, "workspace_id": legacy.workspace_id, "level": "ERROR",
                 "message": f"old failure number {n}", "raw": f"old failure number {n}", "parse_status": "legacy"}
                for n in range(LEGACY_ENTRIES)
            ])
            db.commit()
            legacy_id = legacy.id
        # No ANALYZE on SQLite: the application never runs it, so neither does this.
        if engine.dialect.name == "postgresql":
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                connection.execute(text("ANALYZE"))

        token = client.post("/auth/login", json={"username": "alice", "password": "benchmark-password"}).json()
        headers = {"Authorization": f"Bearer {token['access_token']}"}

        captured = []
        event.listen(engine, "before_cursor_execute",
                     lambda conn, cursor, statement, parameters, context, many: captured.append((statement, parameters)))

        base = f"/logs/{target}/entries"
        middle = datetime(2024, 6, 1, tzinfo=timezone.utc) + timedelta(seconds=5 * args.entries // 2)
        scenarios = [
            ("entries: first page (50)", base),
            ("entries: middle page", f"{base}?offset={args.entries // 2}"),
            ("entries: last page", f"{base}?offset={args.entries - 50}"),
            ("entries: 200 with raw", f"{base}?limit=200&include_raw=true"),
            ("entries: first page + total", f"{base}?include_total=true"),
            ("entries: level=ERROR", f"{base}?level=ERROR"),
            ("entries: level=FATAL + total", f"{base}?level=FATAL&include_total=true"),
            ("entries: service", f"{base}?service=checkout"),
            ("entries: 1 hour in the middle",
             f"{base}?start={middle:%Y-%m-%dT%H:%M:%SZ}&end={middle + timedelta(hours=1):%Y-%m-%dT%H:%M:%SZ}"),
            ("entries: q, common text", f"{base}?q=timeout"),
            ("entries: q, no match (worst case)", f"{base}?q=zzzznomatch"),
            (f"entries: q on legacy log ({LEGACY_ENTRIES:,}), no match", f"/logs/{legacy_id}/entries?q=zzzznomatch"),
            ("summary", f"/logs/{target}/summary"),
            ("document list", "/documents"),
        ]

        version = ""
        with engine.connect() as connection:
            query = "select sqlite_version()" if engine.dialect.name == "sqlite" else "show server_version"
            version = connection.execute(text(query)).scalar()
        print(f"\n{engine.dialect.name} {version} | Python {platform.python_version()} | {platform.system()} "
              f"{platform.release()} | {os.cpu_count()} logical CPUs")
        total_rows = 3 * args.entries + LEGACY_ENTRIES
        print(f"seed {SEED} | measured log {args.entries:,} entries | {total_rows:,} rows in log_entries | "
              f"{args.repeat} requests per scenario")
        print(f"ingest of the measured log: {target_seconds:.1f} s\n")
        print("| Scenario | p50 ms | p95 ms | max ms | SQL statements | Response KB |")
        print("|---|---:|---:|---:|---:|---:|")

        plans = []
        for name, url in scenarios:
            assert client.get(url, headers=headers).status_code == 200, name  # warm-up
            captured.clear()
            response = client.get(url, headers=headers)
            statements = list(captured)
            times = []
            for _ in range(args.repeat):
                began = time.perf_counter()
                response = client.get(url, headers=headers)
                times.append((time.perf_counter() - began) * 1000)
                assert response.status_code == 200, name
            print(f"| {name} | {statistics.median(times):.1f} | {percentile(times, 0.95):.1f} | {max(times):.1f} "
                  f"| {len(statements)} | {len(response.content) / 1024:.1f} |")
            plans.append((name, statements))

        deletions = []
        for document_id in extra:
            began = time.perf_counter()
            assert client.delete(f"/documents/{document_id}", headers=headers).status_code == 204
            deletions.append((time.perf_counter() - began) * 1000)
        print(f"\ndelete a log of {args.entries // 4:,} entries (4 runs): "
              f"median {statistics.median(deletions):.0f} ms, max {max(deletions):.0f} ms")

        if args.plans:
            print_plans(engine, plans)
    finally:
        Base.metadata.drop_all(engine)


def print_plans(engine, plans) -> None:
    """The plan of every statement each scenario ran against log_entries."""
    prefix = "EXPLAIN QUERY PLAN " if engine.dialect.name == "sqlite" else "EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF) "
    with engine.connect() as connection:
        for name, statements in plans:
            print(f"\n## {name}")
            for statement, parameters in statements:
                if "log_entries" not in statement:
                    continue
                rows = connection.exec_driver_sql(prefix + statement, parameters).fetchall()
                print("  " + " ".join(statement.split("FROM", 1)[1].split())[:150])
                for row in rows:
                    print(f"      {row[-1]}")


if __name__ == "__main__":
    sys.exit(main())
