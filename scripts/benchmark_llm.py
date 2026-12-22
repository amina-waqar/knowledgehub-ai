"""
Baseline latency of the local Ollama model on the application's own prompts.

    python scripts/benchmark_llm.py results.json [--repeat 5] [--cold 3]

Seeds synthetic runbooks and logs in a temporary database, asks five fixed
incident questions through the real endpoint to capture the exact prompts and
the retrieval time, then sends each prompt to Ollama with streaming on, the
application's own settings and a fixed seed.

  cold    the model is unloaded from Ollama before the request. The operating
          system may still hold the weights in its file cache, so this is not a
          first-start-after-reboot figure.
  warm    the model is loaded; a unique line at the start of the prompt stops
          Ollama reusing its evaluation of an earlier prompt.
  cached  the same prompt sent again, to show what that reuse is worth.

Needs a local Ollama with the model already pulled; it installs nothing. Close
other heavy programs first. It uses no application data.
"""
import argparse
import json
import os
import platform
import statistics
import sys
import tempfile
import time
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OLLAMA = "http://localhost:11434"
SEED = 1234

# name, incident title, description, question, runbook, log lines
CASES = [
    ("database pool", "Checkout database timeouts", "Requests are failing.",
     "Why are there database timeouts and what should I do?",
     "# Database timeouts\n\nDatabase timeouts are usually caused by connection pool exhaustion. Check pool usage "
     "in pg_stat_activity. If it is above 90 percent, restart the affected application workers.",
     ["database timeout on query orders after 30000 ms", "database connection pool usage at 97 percent"]),
    ("redis latency", "Redis latency spike", "Cart pages are slow.",
     "What is causing the redis latency and how do I check it?",
     "# Redis latency\n\nRun redis-cli --latency against the primary. Look for big keys with redis-cli --bigkeys. "
     "Check whether a snapshot (BGSAVE) started when the latency rose.",
     ["slow response from redis: 1840 ms", "redis latency warning: background save in progress"]),
    ("nginx 502", "Gateway errors", "Some users see 502 pages.",
     "Why is nginx returning 502 errors from the upstream?",
     "# Nginx 502\n\nA 502 means the upstream closed the connection or refused it. Check the upstream process is "
     "running, then compare proxy_read_timeout with the slowest upstream request.",
     ["nginx 502: upstream prematurely closed connection", "upstream connect() failed (111: connection refused)"]),
    ("payment timeouts", "Payment gateway timeouts", "Card payments fail intermittently.",
     "Why are payment gateway timeouts happening and what should I check?",
     "# Payment gateway timeouts\n\nCheck the provider status page. Confirm the client timeout is 10 seconds and "
     "that retries use the same idempotency key. Never retry a capture without one.",
     ["payment gateway timeout for order 4471", "retrying upstream call to payment gateway, attempt 3"]),
    ("auth failures", "Login failures", "Users cannot sign in.",
     "What explains the authentication failures after the deploy?",
     "# Authentication failures\n\nCompare the token signing key version across instances. Check clock skew with "
     "the identity provider; more than 60 seconds rejects valid tokens.",
     ["auth failure: token signature verification failed", "auth failure: token used before issued, clock skew 94s"]),
]


def stats(values):
    values = sorted(values)
    return {"median": statistics.median(values), "min": values[0], "max": values[-1], "n": len(values)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("output")
    parser.add_argument("--repeat", type=int, default=5, help="warm requests per question")
    parser.add_argument("--cold", type=int, default=3, help="cold requests")
    args = parser.parse_args()
    output = os.path.abspath(args.output)

    directory = tempfile.mkdtemp()
    os.environ.update({
        "DATABASE_URL": f"sqlite:///{os.path.join(directory, 'bench.db')}", "SECRET_KEY": "benchmark-only-key",
        "LLM_PROVIDER": "ollama", "LLM_MODEL": "llama3.2:3b", "LLM_BASE_URL": OLLAMA, "LLM_API_KEY": "",
        "USE_PGVECTOR": "false", "ENABLE_DEBUG_ENDPOINTS": "false", "BOOTSTRAP_ADMIN_USERNAME": "",
        "DEMO_USERNAME": "", "HF_HUB_OFFLINE": "1",
    })
    os.chdir(directory)
    sys.path.insert(0, ROOT)

    import httpx
    from fastapi.testclient import TestClient

    import llm
    import main as app
    import models
    from config import settings
    from database import Base, SessionLocal, engine
    from workspaces import create_personal_workspace

    Base.metadata.create_all(engine)
    captured = {}

    async def capture(system, user, evidence=None):
        captured["prompt"] = (system, user, evidence)
        return llm.LLMResult(text="captured", provider="ollama", model="llama3.2:3b")

    llm.generate = capture

    def timed(name):
        original = getattr(app, name)

        def wrapper(*a, **k):
            began = time.perf_counter()
            result = original(*a, **k)
            captured["retrieval_ms"] = captured.get("retrieval_ms", 0) + (time.perf_counter() - began) * 1000
            return result

        setattr(app, name, wrapper)

    timed("retrieve_relevant_chunks")
    timed("retrieve_relevant_log_patterns")

    client = TestClient(app.app)
    prompts = []
    with SessionLocal() as db:
        user = models.User(username="alice", email="alice@example.com",
                           hashed_password=app.get_password_hash("benchmark-password"))
        db.add(user)
        db.flush()
        create_personal_workspace(db, user)
        db.commit()
        user_id, workspace_id = user.id, user.memberships[0].workspace_id

        guide = models.Document(title="Runbooks", type="runbook", status="processed", file_path="x",
                                workspace_id=workspace_id)
        log = models.Document(title="app-log", type="log", status="processed", workspace_id=workspace_id)
        db.add_all([guide, log])
        db.flush()
        for order, (*_, runbook, lines) in enumerate(CASES):
            db.add(models.DocumentChunk(
                document_id=guide.id, workspace_id=workspace_id, chunk_order=order, chunk_text=runbook,
                embedding=app.serialize_embedding(app.generate_embedding(runbook)),
            ))
            db.add_all(models.LogEntry(document_id=log.id, workspace_id=workspace_id, level="ERROR", message=line,
                                       raw=line, line_number=order * 10 + n) for n, line in enumerate(lines))
        incidents = []
        for _, title, description, *_ in CASES:
            incident = models.Incident(title=title, description=description, status="open",
                                       workspace_id=workspace_id, creator_id=user_id)
            db.add(incident)
            db.flush()
            incidents.append(incident.id)
        db.commit()

    token = client.post("/auth/login", json={"username": "alice", "password": "benchmark-password"}).json()
    headers = {"Authorization": f"Bearer {token['access_token']}"}

    def ask(index):
        captured["retrieval_ms"] = 0
        response = client.post(f"/incidents/{incidents[index]}/ask", headers=headers,
                               data={"question": CASES[index][3]})
        assert response.status_code == 200, response.text
        assert response.json()["grounded"], CASES[index][0]
        return captured["retrieval_ms"]

    ask(0)  # loads the embedding model
    retrieval = []
    for index, case in enumerate(CASES):
        samples = [ask(index) for _ in range(10)]
        retrieval.append({"case": case[0], "ms": stats(samples)})
        prompts.append(captured["prompt"])

    http = httpx.Client(base_url=OLLAMA, timeout=900, trust_env=False)

    def unload():
        http.post("/api/generate", json={"model": "llama3.2:3b", "keep_alive": 0}).raise_for_status()
        for _ in range(100):
            if not http.get("/api/ps").json().get("models"):
                return
            time.sleep(0.2)
        raise RuntimeError("the model did not unload")

    def send(index, nonce):
        system, user, evidence = prompts[index]
        payload = llm.ollama_payload(f"[request {nonce}]\n{system}", user, evidence)
        payload["stream"] = True
        payload["options"]["seed"] = SEED
        began, first, final = time.perf_counter(), None, None
        with http.stream("POST", "/api/chat", json=payload) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if not line:
                    continue
                part = json.loads(line)
                if first is None and (part.get("message") or {}).get("content"):
                    first = time.perf_counter()
                if part.get("done"):
                    final = part
        ended = time.perf_counter()
        generation = final["eval_duration"] / 1e9
        return {
            "case": CASES[index][0],
            "load_s": final.get("load_duration", 0) / 1e9,
            "prompt_s": final.get("prompt_eval_duration", 0) / 1e9,
            "ttft_s": first - began,
            "generation_s": generation,
            "total_s": ended - began,
            "input_tokens": final.get("prompt_eval_count", 0),
            "output_tokens": final["eval_count"],
            "tokens_per_s": final["eval_count"] / generation,
            "prompt_tokens_per_s": (
                final["prompt_eval_count"] / (final["prompt_eval_duration"] / 1e9)
                if final.get("prompt_eval_duration") else None
            ),
        }

    results = {
        "environment": {
            "date": time.strftime("%Y-%m-%d"), "platform": platform.platform(), "python": platform.python_version(),
            "logical_cpus": os.cpu_count(), "ollama": http.get("/api/version").json().get("version"),
            "model": next(m for m in http.get("/api/tags").json()["models"] if m["name"] == "llama3.2:3b"),
        },
        "settings": {
            "temperature": settings.LLM_TEMPERATURE, "num_predict": settings.LLM_MAX_TOKENS,
            "num_ctx": settings.OLLAMA_NUM_CTX, "seed": SEED,
        },
        "retrieval": retrieval, "cold": [], "warm": [], "cached": [],
    }

    def keep(kind, sample):
        results[kind].append(sample)
        json.dump(results, open(output, "w", encoding="utf-8"), indent=1)
        print(f"{kind:6} {sample['case']:17} load {sample['load_s']:.2f}s ttft {sample['ttft_s']:.1f}s "
              f"total {sample['total_s']:.1f}s {sample['tokens_per_s']:.1f} tok/s", flush=True)

    for number in range(args.cold):
        unload()
        keep("cold", send(number % len(CASES), uuid.uuid4().hex))
    loaded = http.get("/api/ps").json().get("models") or [{}]
    results["environment"]["loaded_bytes"] = loaded[0].get("size")
    results["environment"]["loaded_bytes_on_gpu"] = loaded[0].get("size_vram")

    for round_number in range(args.repeat):
        for index in range(len(CASES)):
            keep("warm", send(index, uuid.uuid4().hex))
    for index in range(len(CASES)):
        nonce = uuid.uuid4().hex
        send(index, nonce)
        keep("cached", send(index, nonce))

    print("\n| | load s | prompt eval s | first token s | generation s | total s | input tok | output tok | tok/s |")
    print("|---|" + "---:|" * 8)
    for kind in ("cold", "warm", "cached"):
        cells = []
        for key in ("load_s", "prompt_s", "ttft_s", "generation_s", "total_s", "input_tokens", "output_tokens",
                    "tokens_per_s"):
            s = stats([sample[key] for sample in results[kind]])
            cells.append(f"{s['median']:.1f} ({s['min']:.1f}–{s['max']:.1f})")
        print(f"| {kind} n={len(results[kind])} | " + " | ".join(cells) + " |")
    print("\nRetrieval ms (median of 10): " + ", ".join(f"{r['case']} {r['ms']['median']:.0f}" for r in retrieval))
    engine.dispose()
    os.chdir(ROOT)


if __name__ == "__main__":
    main()
