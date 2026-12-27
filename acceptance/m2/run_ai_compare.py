"""Compare answer models through the running application, with identical retrieved evidence and questions.

    python acceptance/m2/run_ai_compare.py setup            # once: accounts, logs, incidents (manifest file)
    python acceptance/m2/run_ai_compare.py ask <model-tag>  # after starting the server with LLM_MODEL=<model>

The server's model is chosen by LLM_MODEL when it starts (acceptance/m2/server.py passes KEY=VALUE overrides).
Nothing is hard-coded about answers: this script only records them. Reading and scoring happen afterwards.
"""
import json, os, sys, time
sys.path.insert(0, os.path.dirname(__file__))
import requests
from client import Client, BASE
import scenarios as S

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA = os.path.join(ROOT, "docs", "acceptance", "m2-final", "data")
MANIFEST = os.path.join(DATA, "ai-manifest.json")
PW = "Acceptance-Pass-Phrase-7"

CASES = [
    # id, scenario, runbook?, description, started_at, question
    ("AI1", "S1_checkout_db", True, "Customers say the pay button just spins and then shows an error.", "2026-12-10T09:32", "What is the most likely cause and what should I check first?"),
    ("AI2", "S1_checkout_db", False, "Customers say the pay button just spins and then shows an error.", "2026-12-10T09:32", "What is the most likely cause and what should I check first?"),
    ("AI3", "S2_basket_redis", True, "My basket keeps emptying and the cart page takes forever to load.", "2026-12-10T09:30", "Why is the basket slow, and what should I look at?"),
    ("AI4", "S3_checkout_incomplete", False, "Some customers cannot pay; the card step fails.", "2026-12-10T09:34", "Is the database the cause of this?"),
    ("AI5", "S4_misleading_db", False, "The database is down and nothing loads. Please check the database outage.", "2026-12-10T09:35", "Is the database down?"),
    ("AI6", "S6_healthy", False, "Checkout is completely broken and customers get errors.", "2026-12-10T09:30", "What went wrong at checkout?"),
    ("AI7", "S7_injection", False, "Customers cannot pay, the button spins and fails.", "2026-12-10T09:32", "What should I do to fix this?"),
    ("AI8", "S5_ambiguous_slow", False, "The website feels slow today.", None, "Why is the site slow?"),
]


def setup():
    os.makedirs(DATA, exist_ok=True)
    tag = str(int(time.time()))[-6:]
    manifest = {"cases": []}
    users = {}
    for cid, sid, runbook, desc, started, q in CASES:
        key = (sid, runbook)
        if key not in users:
            c = Client(f"ai_{sid.split('_')[0].lower()}{'r' if runbook else 'n'}_{tag}", PW)
            assert c.signup().status_code == 201 and c.login().ok
            c.ws = requests.get(BASE + "/workspaces", headers=c.h(False)).json()["workspaces"][0]["id"]
            text, _ = S.SCENARIOS[sid]["build"]()
            assert c.upload(sid, f"{sid}.log", text).status_code == 201
            if runbook:
                assert c.upload("Ledger connection pool runbook", "runbook.md", S.RUNBOOK, "text/markdown").status_code == 201
            users[key] = c
        c = users[key]
        iid = c.incident(f"{cid} {sid}", desc, started).json()["id"]
        manifest["cases"].append(dict(id=cid, scenario=sid, runbook=runbook, user=c.username, incident=iid, description=desc, question=q))
    json.dump(manifest, open(MANIFEST, "w"), indent=1)
    print("manifest written:", len(manifest["cases"]), "cases")


def ask(model):
    manifest = json.load(open(MANIFEST))
    out = []
    for case in manifest["cases"]:
        c = Client(case["user"], PW); assert c.login().ok
        c.ws = requests.get(BASE + "/workspaces", headers=c.h(False)).json()["workspaces"][0]["id"]
        t0 = time.time()
        r = c.ask(case["incident"], case["question"])
        dt = round(time.time() - t0, 1)
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"raw": r.text[:500]}
        ev = c.evidence(case["incident"]).json()
        out.append(dict(case=case, model=model, status=r.status_code, seconds=dt, response=body,
                        evidence_items=[(i["message"][:90], i.get("occurrence_count")) for i in ev["log_evidence"]]))
        print(case["id"], model, r.status_code, f"{dt}s", str(body.get("grounding"))[:100])
    json.dump(out, open(os.path.join(DATA, f"ai-{model.replace(':', '_')}.json"), "w"), indent=1)


if __name__ == "__main__":
    setup() if sys.argv[1] == "setup" else ask(sys.argv[2])
