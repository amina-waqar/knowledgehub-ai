"""
Stage-by-stage latency of POST /incidents/{id}/ask on seeded synthetic data.

    python scripts/benchmark_rag.py                       # mock LLM, temporary SQLite
    python scripts/benchmark_rag.py --provider ollama --repeat 3
    python scripts/benchmark_rag.py --postgres-url postgresql+psycopg://...
    python scripts/benchmark_rag.py --app-dir <copy of an older version>

It never uses your database. --postgres-url must be empty and disposable.
--provider ollama sends only the synthetic data, to a local Ollama.

The timings are taken from outside the application, by wrapping its functions,
so the same script measures different versions of the code:
  chunks    retrieve_relevant_chunks (embedding the question + vector search)
  logs      retrieve_relevant_log_patterns
  context   from the end of log retrieval until llm.generate is called
  llm       llm.generate
  total     the whole request
With the mock provider "llm" is a fixed 50 ms sleep and says nothing about a model.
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
import tracemalloc
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEED = 4321
LEGACY_ENTRIES = 5_000

SERVICES = ["checkout", "payments-api", "cart", "nginx", "auth"]
MESSAGES = [
    "request completed in {n} ms", "payment gateway timeout for order {n}", "slow response from redis: {n} ms",
    "user {n} logged in", "connection pool usage at {n} percent", "cache miss for key item:{n}",
    "retrying upstream call, attempt {n}", "health check passed",
]
TOPICS = ["payment gateway timeout", "redis latency", "database connection pool", "nginx 502 upstream", "auth failures"]


def synthetic_log(entries: int, seed: int) -> bytes:
    chooser = random.Random(seed)
    moment = datetime(2024, 6, 1, tzinfo=timezone.utc)
    lines = []
    for _ in range(entries):
        moment += timedelta(seconds=5)
        level = chooser.choices(["DEBUG", "INFO", "WARN", "ERROR", "FATAL"], [15, 70, 10, 4.5, 0.5])[0]
        lines.append(json.dumps({
            "ts": moment.strftime("%Y-%m-%dT%H:%M:%SZ"), "level": level, "service": chooser.choice(SERVICES),
            "msg": chooser.choice(MESSAGES).format(n=chooser.randrange(5000)),
        }))
    return ("\n".join(lines) + "\n").encode()


# name, incident title, incident description, question
CASES = [
    ("typical", "Checkout payment timeouts", "Payment requests are failing for some customers.",
     "Why are payment gateway timeouts happening and what should I check?"),
    ("common words", "Slow requests", "Requests are slow.", "Which request completed slowly and why was the response slow?"),
    ("no evidence", "Qzxv blorf", "Plugh xyzzy.", "frobnicate quux wibble?"),
    ("oversized", "Stacktrace flood", "stacktrace " + "the service printed a very long report. " * 2500,
     "What does the stacktrace show?"),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--app-dir", default=ROOT)
    parser.add_argument("--provider", choices=["mock", "ollama"], default="mock")
    parser.add_argument("--model", default="llama3.2:3b")
    parser.add_argument("--entries", type=int, default=50_000)
    parser.add_argument("--repeat", type=int, default=15)
    parser.add_argument("--postgres-url")
    args = parser.parse_args()
    app_dir = os.path.abspath(args.app_dir)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        os.environ.update({
            "DATABASE_URL": args.postgres_url or f"sqlite:///{os.path.join(directory, 'bench.db')}",
            "SECRET_KEY": "benchmark-only-key", "LLM_PROVIDER": args.provider,
            "LLM_MODEL": args.model if args.provider == "ollama" else "",
            "LLM_BASE_URL": "http://localhost:11434" if args.provider == "ollama" else "", "LLM_API_KEY": "",
            "LLM_TIMEOUT_SECONDS": "600", "USE_PGVECTOR": "true", "ENABLE_DEBUG_ENDPOINTS": "false",
            "BOOTSTRAP_ADMIN_USERNAME": "", "DEMO_USERNAME": "", "HF_HUB_OFFLINE": "1",
        })
        os.chdir(directory)
        sys.path.insert(0, app_dir)
        try:
            run(args)
        finally:
            os.chdir(ROOT)
            if "database" in sys.modules:
                sys.modules["database"].engine.dispose()
    return 0


def run(args) -> None:
    import httpx
    from fastapi.testclient import TestClient
    from sqlalchemy import event, inspect, text

    import llm
    import log_ingestion
    import main
    import models
    from database import Base, SessionLocal, engine
    from workspaces import create_personal_workspace

    if inspect(engine).get_table_names():
        sys.exit("The database is not empty. Point --postgres-url at a disposable, empty one.")
    if engine.dialect.name == "postgresql":
        with engine.begin() as connection:
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.create_all(engine)
    try:
        client = TestClient(main.app)
        chooser = random.Random(SEED)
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

            for index, (name, (user_id, workspace_id)) in enumerate(users.items()):
                log_ingestion.ingest_log(
                    db, file=io.BytesIO(synthetic_log(args.entries, SEED + index)), workspace_id=workspace_id,
                    uploader_id=user_id, title=f"{name}-log", original_filename="a.log", service=None,
                )
                runbook = models.Document(title=f"{name}-runbook", type="runbook", status="processed",
                                          file_path="unused", uploader_id=user_id, workspace_id=workspace_id)
                db.add(runbook)
                db.flush()
                for order in range(100):
                    topic = TOPICS[order % len(TOPICS)]
                    body = f"Runbook for {topic}, step {order}. " + " ".join(
                        chooser.choice(["Check", "the", "service", "logs", "metrics", "restart", "verify", "pool"])
                        for _ in range(110)
                    )
                    db.add(models.DocumentChunk(
                        document_id=runbook.id, workspace_id=workspace_id, chunk_order=order, chunk_text=body,
                        embedding=main.serialize_embedding(main.generate_embedding(body)), embedding_model="bench",
                    ))
                db.commit()

            user_id, workspace_id = users["alice"]
            legacy = models.Document(title="legacy", type="log", status="processed",
                                     uploader_id=user_id, workspace_id=workspace_id)
            db.add(legacy)
            db.flush()
            db.execute(models.LogEntry.__table__.insert(), [
                {
                    "document_id": legacy.id, "workspace_id": workspace_id, "level": "ERROR", "parse_status": "legacy",
                    # Old rows: a secret in some, and a few very long stack traces.
                    "message": (f"stacktrace {n} " + "frame at module.function line 10; " * 150 if n % 500 == 0
                                else f"payment gateway timeout {n} password=synthetic-{n}"),
                    "raw": "",
                }
                for n in range(LEGACY_ENTRIES)
            ])
            db.commit()

            incidents = {}
            for case, title, description, _ in CASES:
                incident = models.Incident(title=title, description=description, workspace_id=workspace_id,
                                           creator_id=user_id, status="open")
                db.add(incident)
                db.commit()
                incidents[case] = incident.id

        token = client.post("/auth/login", json={"username": "alice", "password": "benchmark-password"}).json()
        headers = {"Authorization": f"Bearer {token['access_token']}"}

        record: dict = {}

        def timed(module, name, key):
            original = getattr(module, name)

            def wrapper(*a, **k):
                began = time.perf_counter()
                result = original(*a, **k)
                record[key] = (time.perf_counter() - began) * 1000
                record[key + "_ended"] = time.perf_counter()
                record[key + "_result"] = result
                return result

            setattr(module, name, wrapper)
            return original

        timed(main, "retrieve_relevant_chunks", "chunks")
        log_retrieval = timed(main, "retrieve_relevant_log_patterns", "logs")

        real_generate = llm.generate

        async def generate(*prompt):  # (system, user) or (system, user, evidence)
            began = time.perf_counter()
            record["context"] = (began - record["logs_ended"]) * 1000
            record["prompt_chars"] = sum(len(part) for part in prompt if part)
            result = await real_generate(*prompt)
            record["llm"] = (time.perf_counter() - began) * 1000
            record["degraded"] = result.degraded
            return result

        llm.generate = generate

        real_post = httpx.AsyncClient.post

        async def post(self, *a, **k):
            response = await real_post(self, *a, **k)
            data = response.json()
            record["input_tokens"] = data.get("prompt_eval_count")
            record["output_tokens"] = data.get("eval_count")
            return response

        httpx.AsyncClient.post = post

        statements = []
        event.listen(engine, "before_cursor_execute", lambda *a: statements.append(1))

        def ask(case, question, suffix=""):
            record.clear()
            statements.clear()
            began = time.perf_counter()
            response = client.post(f"/incidents/{incidents[case]}/ask", headers=headers,
                                   data={"question": question + suffix})
            record["total"] = (time.perf_counter() - began) * 1000
            assert response.status_code == 200, response.text
            record["queries"] = len(statements)
            return response

        print(f"\n{engine.dialect.name} | provider {args.provider}"
              + (f" ({args.model})" if args.provider == "ollama" else " (no model: fixed 50 ms sleep)")
              + f" | Python {platform.python_version()} | {os.cpu_count()} logical CPUs")
        print(f"seed {SEED} | {args.entries:,} entries per workspace + {LEGACY_ENTRIES:,} old ones in the measured one"
              f" | 100 runbook chunks per workspace | {args.repeat} requests per case | medians in ms\n")
        tokens = "input tokens" if args.provider == "ollama" else "est. tokens (chars/4)"
        print(f"| Case | chunks | logs | context | llm | total | SQL | prompt chars | {tokens} | output tokens |"
              " response KB | log retrieval peak MB |")
        print("|---|" + "---:|" * 11)
        ask(CASES[0][0], CASES[0][3])  # warm-up: loads the embedding model (and the LLM)

        for case, _, _, question in CASES:
            samples = []
            for number in range(args.repeat):
                # A different suffix each time, so a model's prompt cache cannot shorten the work.
                response = ask(case, question, f" (request {number})" if args.provider == "ollama" else "")
                assert not record["degraded"], response.json()["llm"]
                samples.append(dict(record))

            tracemalloc.start()
            with SessionLocal() as db:
                log_retrieval(db, question, db.get(models.Incident, incidents[case]), 5)
            peak = tracemalloc.get_traced_memory()[1] / 1e6
            tracemalloc.stop()

            def median(key):
                return statistics.median(sample[key] for sample in samples)

            if args.provider == "ollama":
                # Ollama counts only tokens it had to evaluate; the largest is the closest to the full prompt.
                input_tokens = max(sample["input_tokens"] for sample in samples)
                output_tokens = f"{median('output_tokens'):.0f}"
            else:
                input_tokens, output_tokens = round(median("prompt_chars") / 4), "-"
            print(f"| {case} | {median('chunks'):.1f} | {median('logs'):.1f} | {median('context'):.1f} "
                  f"| {median('llm'):.0f} | {median('total'):.0f} | {median('queries'):.0f} "
                  f"| {median('prompt_chars'):,.0f} | {input_tokens:,} | {output_tokens} "
                  f"| {len(response.content) / 1024:.1f} | {peak:.1f} |", flush=True)
    finally:
        Base.metadata.drop_all(engine)


if __name__ == "__main__":
    sys.exit(main())
