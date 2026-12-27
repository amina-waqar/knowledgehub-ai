"""Start / stop the Milestone 2 acceptance server (isolated database and uploads, port 8765).

    python acceptance/m2/server.py start <closed|invite|open> [KEY=VALUE ...]
    python acceptance/m2/server.py stop

Isolation: every setting that selects data is set explicitly here, so nothing is taken from the project
.env (python-dotenv never overrides a variable that is already set). The accounts the app creates at start-up
are dedicated synthetic ones, not the bootstrap or demo accounts from .env. The script refuses to start if the
resolved database or upload directory is not the Milestone 2 one.

Process ownership: the pid of the server this script started is kept in a file together with its start time.
Before stopping, the script checks that the pid is still alive, that its command line is this uvicorn
command, and that its start time matches the record. Anything else is left alone.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PIDFILE = os.path.join(tempfile.gettempdir(), "loglens-m2-acceptance.pid")
LOGFILE = os.path.join(tempfile.gettempdir(), "loglens-m2-acceptance.log")
PORT = 8765
DB = os.path.join(ROOT, "milestone2_acceptance.db").replace("\\", "/")
UPLOADS = os.path.join(ROOT, "milestone2_acceptance_uploads")

# Synthetic, local-only values. Not used anywhere else.
SYNTH = {
    "SECRET_KEY": "m2-acceptance-secret-key-not-for-any-other-use-0001",
    "BOOTSTRAP_ADMIN_USERNAME": "m2_acc_admin",
    "BOOTSTRAP_ADMIN_EMAIL": "m2_acc_admin@example.invalid",
    "BOOTSTRAP_ADMIN_PASSWORD": "Acc-Admin-Synthetic-91",
    "DEMO_USERNAME": "m2_acc_demo",
    "DEMO_EMAIL": "m2_acc_demo@example.invalid",
    "DEMO_PASSWORD": "Acc-Demo-Synthetic-92",
}


def _ps(cmd):
    r = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True)
    return r.stdout.strip()


def _proc_info(pid):
    out = _ps(f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId={pid}'; if($p){{ConvertTo-Json @{{cmd=$p.CommandLine;start=[string]$p.CreationDate}}}}")
    return json.loads(out) if out else None


def stop():
    if not os.path.exists(PIDFILE):
        print("no record of a server started by this script; nothing stopped")
        return
    rec = json.load(open(PIDFILE))
    info = _proc_info(rec["pid"])
    if info is None:
        print("recorded pid is gone; removing record")
    elif "uvicorn" in (info["cmd"] or "") and "main:app" in info["cmd"] and info["start"] == rec["start"]:
        subprocess.run(["taskkill", "/PID", str(rec["pid"]), "/T", "/F"], capture_output=True)
        print("stopped pid", rec["pid"])
    else:
        print("recorded pid no longer matches the server this script started; NOT stopping it")
    os.remove(PIDFILE)


def start(mode, extra):
    if mode not in ("closed", "invite", "open"):
        sys.exit("mode must be closed, invite or open")
    if os.path.exists(PIDFILE):
        stop()
        time.sleep(1)
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2)
        sys.exit(f"port {PORT} is already served by a process this script did not start; refusing")
    except Exception:
        pass
    env = dict(os.environ)
    env.update(SYNTH)
    env.update({
        "DATABASE_URL": f"sqlite:///{DB}",
        "UPLOAD_DIR": UPLOADS,
        "LLM_PROVIDER": "ollama",
        "LLM_BASE_URL": "http://localhost:11434",
        "LLM_MODEL": "llama3.2:3b",
        "LLM_TIMEOUT_SECONDS": "600",
        "REGISTRATION_MODE": mode,
        "USE_PGVECTOR": "false",
        "UPLOADS_REQUIRE_GLOBAL_ADMIN": "false",
    })
    for kv in extra:
        k, v = kv.split("=", 1)
        env[k] = v
    # Enforce isolation after overrides too.
    assert env["DATABASE_URL"].endswith("milestone2_acceptance.db"), "database is not the Milestone 2 one"
    assert os.path.basename(env["UPLOAD_DIR"].rstrip("\\/")) == "milestone2_acceptance_uploads", "uploads are not the Milestone 2 ones"
    os.makedirs(UPLOADS, exist_ok=True)
    log = open(LOGFILE, "ab")
    py = os.path.join(ROOT, "venv", "Scripts", "python.exe")
    p = subprocess.Popen([py, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(PORT)] + os.environ.get("M2_UVICORN_ARGS", "").split(),
                         cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    info = _proc_info(p.pid)
    json.dump({"pid": p.pid, "start": info["start"] if info else ""}, open(PIDFILE, "w"))
    for _ in range(90):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2)
            print("up pid", p.pid, "mode", mode)
            return
        except Exception:
            time.sleep(1)
    print("did not come up; see", LOGFILE)
    sys.exit(1)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("start", "stop"):
        sys.exit(__doc__)
    stop() if sys.argv[1] == "stop" else start(sys.argv[2], sys.argv[3:])
