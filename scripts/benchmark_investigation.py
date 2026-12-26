"""
Time the investigation engine, the cluster list and ingestion on a generated dataset.

    python scripts/benchmark_investigation.py datasets/large-dev-s1 [--database-url URL]
        [--repeat 5] [--plans] [--ingest-overhead] [--json out.json]

Everything runs in a temporary database (SQLite file by default, or the empty
PostgreSQL database named by --database-url, which is emptied first: use a
throwaway one). Nothing existing is read or changed.

Measured, per dataset:
  ingest            seconds to upload all files through the real endpoint
  investigate       median and p95 milliseconds for the engine, with and without a start time
  keyword           the same for the previous retrieval (rag.retrieve_relevant_log_patterns)
  statements        SQL statements one investigation sends
  memory            peak Python memory during one investigation (tracemalloc)
  clusters          the cluster list for the largest document, through the endpoint
  payload           bytes of the evidence response vs the previous patterns
  --plans           the database's own plan for each distinct statement
  --ingest-overhead ingest again with template/id computation switched off

A fixed CPU workload runs before and after, so drift on a busy machine shows up.
Figures are for this machine and dataset; they are measurements, not guarantees.
"""
import argparse
import json
import os
import shutil
import sys
import time
import tracemalloc

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from evaluation import harness  # noqa: E402
from evaluation.eval_retrieval import NOTICE_DELAY, load_truth, parse_time  # noqa: E402
from evaluation.metrics import percentile  # noqa: E402

import investigation  # noqa: E402
import log_ingestion  # noqa: E402
import models  # noqa: E402
import rag  # noqa: E402
from sqlalchemy import event, text  # noqa: E402


def calibrate():
    started = time.perf_counter()
    sum(sorted((i * 7919) % 100003 for i in range(400_000)))
    return round((time.perf_counter() - started) * 1000, 1)


def ingest(dataset, manifest, database_url, plain):
    directory = harness.temporary_directory()
    loaded = harness.Loaded(directory, database_url)
    saved = (log_ingestion.clustering.template_of, log_ingestion.clustering.correlation_id)
    if plain:
        log_ingestion.clustering.template_of = lambda message: ""
        log_ingestion.clustering.correlation_id = lambda raw: None
    started = time.perf_counter()
    try:
        loaded.upload(dataset, manifest)
    finally:
        log_ingestion.clustering.template_of, log_ingestion.clustering.correlation_id = saved
    return loaded, directory, time.perf_counter() - started


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("dataset")
    parser.add_argument("--database-url")
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--plans", action="store_true")
    parser.add_argument("--covering-index", action="store_true",
                        help="add (workspace_id, template_hash, level, timestamp, id) after ingest, to measure what it would buy")
    parser.add_argument("--ingest-overhead", action="store_true")
    parser.add_argument("--json")
    args = parser.parse_args()
    dataset = os.path.abspath(args.dataset)
    with open(os.path.join(dataset, "inputs", "manifest.json"), encoding="utf-8") as handle:
        manifest = json.load(handle)
    incidents, _ = load_truth(dataset)
    report = {"dataset": os.path.basename(dataset), "backend": "postgresql" if args.database_url else "sqlite",
              "events": manifest.get("events") or manifest.get("logical_events"), "calibration_ms": [calibrate()]}

    directory = None
    plain_dir = None
    try:
        if args.ingest_overhead:
            plain, plain_dir, seconds = ingest(dataset, manifest, args.database_url, True)
            report["ingest_seconds_without_clustering"] = round(seconds, 2)
            plain.close()
        loaded, directory, seconds = ingest(dataset, manifest, args.database_url, False)
        report["ingest_seconds"] = round(seconds, 2)
        with loaded.sessions() as db:
            report["entries"] = db.query(models.LogEntry).count()
            report["templates"] = db.query(models.LogEntry.template_hash).distinct().count()

        if args.covering_index:
            with loaded.engine.begin() as connection:
                connection.exec_driver_sql(
                    "CREATE INDEX ix_experiment_cover ON log_entries (workspace_id, template_hash, level, timestamp, id)")
                if loaded.engine.dialect.name == "sqlite":
                    connection.exec_driver_sql("ANALYZE")
            report["covering_index"] = True
        cases = []
        for truth in incidents:
            for mode in ("text", "timed"):
                started = None
                if mode == "timed":
                    started = (parse_time(truth["window"]["start"]) + NOTICE_DELAY).isoformat().replace("+00:00", "Z")
                cases.append((mode, loaded.create_incident(truth["title"], truth["description"], started)))

        counts = []
        statement_counts = []
        statements = []

        def record(conn, cursor, statement, parameters, context, executemany):
            counts.append(1)
            statements.append((statement, parameters))

        event.listen(loaded.engine, "before_cursor_execute", record)
        timings = {"investigate/text": [], "investigate/timed": [], "keyword": []}
        for _ in range(args.repeat):
            for mode, incident_id in cases:
                with loaded.sessions() as db:
                    incident = db.get(models.Incident, incident_id)
                    counts.clear()
                    started = time.perf_counter()
                    investigation.investigate(db, incident, "", 5)
                    timings[f"investigate/{mode}"].append((time.perf_counter() - started) * 1000)
                    statement_counts.append(len(counts))
                    started = time.perf_counter()
                    rag.retrieve_relevant_log_patterns(db, "", incident, 5)
                    timings["keyword"].append((time.perf_counter() - started) * 1000)
        event.remove(loaded.engine, "before_cursor_execute", record)
        report["statements_per_investigation"] = {"min": min(statement_counts), "max": max(statement_counts)}
        report["latency_ms"] = {
            name: {"median": round(percentile(values, 0.5), 1), "p95": round(percentile(values, 0.95), 1),
                   "max": round(max(values), 1), "n": len(values)}
            for name, values in timings.items()
        }

        with loaded.sessions() as db:
            incident = db.get(models.Incident, cases[-1][1])
            tracemalloc.start()
            found = investigation.investigate(db, incident, "", 5)
            report["peak_memory_mb"] = round(tracemalloc.get_traced_memory()[1] / 1e6, 2)
            tracemalloc.stop()
            report["scanned"] = found.scanned
            old = rag.retrieve_relevant_log_patterns(db, "", incident, 5)
        items, _ = rag.select_log_evidence(found.items)
        report["payload_bytes"] = {"evidence": len(json.dumps(items)), "previous_patterns": len(json.dumps(old, default=str))}

        with loaded.sessions() as db:
            largest = db.execute(text(
                "SELECT document_id FROM log_entries GROUP BY document_id ORDER BY count(*) DESC LIMIT 1")).scalar()
        clusters = []
        for _ in range(args.repeat):
            started = time.perf_counter()
            reply = loaded.client.get(f"/logs/{largest}/clusters", headers=loaded.headers)
            clusters.append((time.perf_counter() - started) * 1000)
        assert reply.status_code == 200
        report["clusters_ms"] = {"median": round(percentile(clusters, 0.5), 1), "p95": round(percentile(clusters, 0.95), 1)}
        template = reply.json()["clusters"][0]["template"]
        started = time.perf_counter()
        loaded.client.get(f"/logs/{largest}/entries", headers=loaded.headers, params={"template": template, "limit": 50})
        report["entries_by_template_ms"] = round((time.perf_counter() - started) * 1000, 1)

        if args.plans:
            plans = {}
            seen = set()
            with loaded.engine.connect() as connection:
                for statement, parameters in statements[:80]:
                    head = statement.split("FROM")[0][:60] + statement.split("WHERE")[-1][:60]
                    if not statement.lstrip().upper().startswith("SELECT") or head in seen:
                        continue
                    seen.add(head)
                    prefix = "EXPLAIN QUERY PLAN " if loaded.engine.dialect.name == "sqlite" else "EXPLAIN "
                    try:
                        rows = connection.exec_driver_sql(prefix + statement, parameters).fetchall()
                    except Exception as error:  # a plan we cannot get is reported, not hidden
                        rows = [(f"could not explain: {type(error).__name__}",)]
                    plans[statement[:110].replace("\n", " ")] = [" | ".join(str(c) for c in row) for row in rows]
            report["plans"] = plans
        report["calibration_ms"].append(calibrate())
    finally:
        try:
            loaded.close()
        except Exception:
            pass
        for path in (directory, plain_dir):
            if path:
                shutil.rmtree(path, ignore_errors=True)

    print(json.dumps({k: v for k, v in report.items() if k != "plans"}, indent=1))
    for statement, rows in report.get("plans", {}).items():
        print(f"\n{statement}")
        for row in rows:
            print("   ", row[:200])
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=1)


if __name__ == "__main__":
    main()
