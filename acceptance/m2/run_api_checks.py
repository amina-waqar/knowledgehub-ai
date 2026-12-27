"""API-level acceptance checks. One section per run, against the server started by server.py.

    python acceptance/m2/run_api_checks.py <closed|invite|open|ratelimit|isolation|privacy>

Every check appends one line to docs/acceptance/m2-final/data/api-results.jsonl: id, name, expected, actual,
status (pass|fail|partial). Synthetic credentials only; nothing secret is written to the results.
"""
import json, os, sqlite3, sys, threading, time
from datetime import datetime, timedelta, timezone
import requests

sys.path.insert(0, os.path.dirname(__file__))
from client import Client, BASE
import scenarios as S

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, "docs", "acceptance", "m2-final", "data", "api-results.jsonl")
DB = os.path.join(ROOT, "milestone2_acceptance.db")
PW = "Acceptance-Pass-Phrase-7"
ADMIN = ("m2_acc_admin", "Acc-Admin-Synthetic-91")
DEMO = ("m2_acc_demo", "Acc-Demo-Synthetic-92")
tag = str(int(time.time()))[-6:]
section = sys.argv[1]


def rec(cid, name, expected, actual, ok, partial=False):
    status = "pass" if ok else ("partial" if partial else "fail")
    line = dict(section=section, id=cid, name=name, expected=expected, actual=str(actual)[:300], status=status)
    open(OUT, "a", encoding="utf-8").write(json.dumps(line) + "\n")
    print(f"[{status.upper():7s}] {cid} {name} -> {str(actual)[:140]}")


def detail(r):
    try:
        d = r.json().get("detail")
        return d if isinstance(d, str) else json.dumps(d)[:200]
    except Exception:
        return r.text[:120]


def workspaces(c):
    d = requests.get(BASE + "/workspaces", headers=c.h(False)).json()
    return d["workspaces"] if isinstance(d, dict) else d


def admin():
    c = Client(*ADMIN)
    assert c.login().ok
    return c


def dbq(sql, *a):
    con = sqlite3.connect(DB)
    try:
        cur = con.execute(sql, a); con.commit(); return cur.fetchall()
    finally:
        con.close()


if section == "closed":
    cfg = requests.get(BASE + "/auth/config").json()
    rec("A1", "closed mode advertises no signup", "registration=closed, signup_available=false", cfg, cfg["registration"] == "closed" and not cfg["signup_available"])
    r = Client(f"closed_{tag}", PW).signup()
    rec("A2", "backend refuses direct signup in closed mode", "403", f"{r.status_code} {detail(r)}", r.status_code == 403)
    r = Client(f"closed2_{tag}", PW).signup(invite="not-a-real-code")
    rec("A3", "closed mode also refuses a signup carrying an invitation code", "403", f"{r.status_code}", r.status_code == 403)
    n = dbq("select count(*) from users where username like ?", f"closed%_{tag}")[0][0]
    rec("A4", "no account was created by the refused attempts", "0 rows", n, n == 0)
    d = Client(*DEMO); r = d.login()
    rec("A5", "existing (synthetic) user can still sign in in closed mode", "200", r.status_code, r.status_code == 200)
    r = requests.post(BASE + "/auth/login", json={"username": DEMO[0], "password": "wrong-password-xyz"})
    rec("A6", "wrong password is refused", "401 generic", f"{r.status_code} {detail(r)}", r.status_code == 401)
    r2 = requests.post(BASE + "/auth/login", json={"username": "no_such_user_zz", "password": "wrong-password-xyz"})
    rec("A7", "unknown user and wrong password give the same answer", "same status and message", f"{r2.status_code} {detail(r2)}", (r.status_code, detail(r)) == (r2.status_code, detail(r2)))

elif section == "invite":
    a = admin()
    cfg = requests.get(BASE + "/auth/config").json()
    rec("B1", "invite mode advertises invitation requirement", "invite_required=true", cfg, cfg["registration"] == "invite" and cfg["invite_required"])
    r = Client(f"inv0_{tag}", PW).signup()
    rec("B2", "signup without a code refused", "4xx", f"{r.status_code} {detail(r)}", r.status_code in (400, 403, 422))
    r = Client(f"inv0b_{tag}", PW).signup(invite="definitely-wrong-code")
    rec("B3", "signup with an invalid code refused with a generic message", "4xx", f"{r.status_code} {detail(r)}", r.status_code in (400, 403))
    non_admin = Client(*DEMO); non_admin.login()
    r = requests.post(BASE + "/admin/invitations", headers=non_admin.h(False), json={})
    rec("B4", "a non-admin cannot create invitations", "403", r.status_code, r.status_code == 403)
    r = requests.post(BASE + "/admin/invitations", headers=a.h(False), json={"expires_in_hours": 2, "note": "acceptance A"})
    inv = r.json(); code = inv["code"]
    rec("B5", "admin creates an invitation; code returned once", "201 with code", r.status_code, r.status_code == 201 and len(code) >= 20)
    lst = requests.get(BASE + "/admin/invitations", headers=a.h(False)).json()
    leaked = json.dumps(lst)
    rec("B6", "invitation list never shows the code or its hash", "no code/code_hash", "code present" if code in leaked or "code_hash" in leaked else "absent", code not in leaked and "code_hash" not in leaked)
    stored = dbq("select code_hash from invitations where id=?", inv["id"])[0][0]
    rec("B7", "the code is not stored in clear text", "hash only", f"len={len(stored)} equal_to_code={stored == code}", stored != code and len(stored) == 64)
    u = Client(f"inv1_{tag}", PW); r = u.signup(invite=code)
    rec("B8", "valid code creates an account", "201", r.status_code, r.status_code == 201)
    r = Client(f"inv1b_{tag}", PW).signup(invite=code)
    rec("B9", "the same code cannot be used twice", "4xx", f"{r.status_code} {detail(r)}", r.status_code in (400, 403))
    st = requests.get(BASE + "/admin/invitations", headers=a.h(False)).json()["invitations"]
    st = [x for x in st if x["id"] == inv["id"]][0]
    rec("B10", "list shows the invitation as used", "status used/redeemed", st["status"], st["status"] in ("used", "redeemed"))
    rec("B11", "an invited user gets a private personal workspace", "login ok, one workspace", u.login().status_code, u.login().ok and len(workspaces(u)) >= 1)
    # revoke
    c2 = requests.post(BASE + "/admin/invitations", headers=a.h(False), json={"expires_in_hours": 2}).json()
    r = requests.delete(f"{BASE}/admin/invitations/{c2['id']}", headers=a.h(False))
    rec("B12", "admin revokes an unused invitation", "200", r.status_code, r.status_code == 200)
    r = Client(f"inv2_{tag}", PW).signup(invite=c2["code"])
    rec("B13", "a revoked code cannot be redeemed", "4xx", f"{r.status_code} {detail(r)}", r.status_code in (400, 403))
    r = requests.delete(f"{BASE}/admin/invitations/{inv['id']}", headers=a.h(False))
    rec("B14", "a used invitation cannot be revoked", "409", r.status_code, r.status_code == 409)
    # expiry (the row is a synthetic invitation made above in the isolated database)
    c3 = requests.post(BASE + "/admin/invitations", headers=a.h(False), json={"expires_in_hours": 1}).json()
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S.%f")
    dbq("update invitations set expires_at=? where id=?", past, c3["id"])
    r = Client(f"inv3_{tag}", PW).signup(invite=c3["code"])
    rec("B15", "an expired code is refused", "4xx", f"{r.status_code} {detail(r)}", r.status_code in (400, 403))
    # failed account creation does not burn the code
    c4 = requests.post(BASE + "/admin/invitations", headers=a.h(False), json={"expires_in_hours": 2}).json()
    r = Client(f"inv1_{tag}", PW).signup(invite=c4["code"])  # username already taken
    rec("B16", "duplicate username with a valid code fails", "4xx", f"{r.status_code} {detail(r)}", r.status_code in (400, 409, 422))
    r = Client(f"inv4_{tag}", "short").signup(invite=c4["code"])
    rec("B17", "weak password with a valid code fails", "4xx", f"{r.status_code}", r.status_code in (400, 422))
    r = Client(f"inv5_{tag}", PW).signup(invite=c4["code"])
    rec("B18", "after failed attempts the code is still usable once", "201", r.status_code, r.status_code == 201)
    # concurrency
    c5 = requests.post(BASE + "/admin/invitations", headers=a.h(False), json={"expires_in_hours": 2}).json()
    codes = []
    def go(i):
        codes.append(Client(f"race{i}_{tag}", PW).signup(invite=c5["code"]).status_code)
    ts = [threading.Thread(target=go, args=(i,)) for i in range(10)]
    [t.start() for t in ts]; [t.join() for t in ts]
    rec("B19", "10 simultaneous redemptions of one code: exactly one account", "one 201, nine refusals", sorted(codes), codes.count(201) == 1)
    n = dbq("select count(*) from users where username like ?", f"race%_{tag}")[0][0]
    rec("B20", "only one account row exists for the raced code", "1", n, n == 1)

elif section == "open":
    cfg = requests.get(BASE + "/auth/config").json()
    rec("C1", "open mode advertises signup", "signup_available=true", cfg, cfg["signup_available"] and cfg["registration"] == "open")
    u = Client(f"open1_{tag}", PW); r = u.signup()
    rec("C2", "signup succeeds", "201, no password in response", r.status_code, r.status_code == 201 and PW not in r.text and "hashed" not in r.text)
    rec("C3", "login returns a token", "200", u.login().status_code, u.token is not None)
    ws = workspaces(u)
    rec("C4", "a private personal workspace exists after signup", "exactly one, owned by the user", [(w.get("name"), w.get("role")) for w in ws], len(ws) == 1 and ws[0].get("role") == "owner")
    r = Client(f"open1_{tag}", PW, email=f"other_{tag}@example.com").signup()
    d1 = (r.status_code, detail(r))
    rec("C5", "duplicate username refused", "4xx", d1, r.status_code in (400, 409, 422))
    r = Client(f"open2_{tag}", PW, email=u.email).signup()
    d2 = (r.status_code, detail(r))
    rec("C6", "duplicate email refused", "4xx", d2, r.status_code in (400, 409, 422))
    rec("C7", "duplicate messages: does the app reveal which one exists?", "same message for both (generic) - documented as not an anti-enumeration guarantee", f"username: {d1[1]!r} | email: {d2[1]!r}", d1[1] == d2[1], partial=True)
    r = Client(f"open3_{tag}", "short").signup()
    rec("C8", "short password refused", "4xx", f"{r.status_code} {detail(r)[:100]}", r.status_code in (400, 422))
    r = Client(f"open4_{tag}", "password1234").signup()
    rec("C9", "very common password refused", "4xx", f"{r.status_code} {detail(r)[:100]}", r.status_code in (400, 422))
    long_pw = "Long-Pass-Phrase-" + "x" * 90  # 107 characters; the first 72 bytes are identical to the sibling below
    a1 = Client(f"open5_{tag}", long_pw); r = a1.signup()
    rec("C10", "a 107 character password is accepted", "201", r.status_code, r.status_code == 201)
    r = requests.post(BASE + "/auth/login", json={"username": a1.username, "password": long_pw[:72] + "DIFFERENT-TAIL"})
    rec("C11", "bcrypt 72-byte limit: a password differing only after byte 72 is refused", "401", r.status_code, r.status_code == 401)
    r = requests.post(BASE + "/auth/login", json={"username": a1.username, "password": long_pw})
    rec("C12", "the full long password signs in", "200", r.status_code, r.status_code == 200)
    r = Client(f"open6_{tag}", "x" * 129 + "Aa1!").signup()
    rec("C13", "password over 128 characters refused", "4xx", r.status_code, r.status_code in (400, 422))
    r = Client(f"open7_{tag}", PW, email="not-an-email").signup()
    rec("C14", "invalid email refused", "422", r.status_code, r.status_code == 422)
    r = Client("a b", PW).signup()
    rec("C15", "invalid username refused", "4xx", r.status_code, r.status_code in (400, 422))
    r = requests.post(BASE + "/auth/login", json={"username": u.username, "password": PW})
    tok = r.json()["access_token"]
    rec("C16", "the login response carries only the token", "no password/hash", list(r.json().keys()), "password" not in r.text.lower().replace(PW, ""))
    r = requests.get(BASE + "/me", headers={"Authorization": "Bearer " + tok + "x"})
    rec("C17", "a tampered token is rejected", "401", r.status_code, r.status_code == 401)

elif section == "ratelimit":
    # Server started with AUTH_RATE_WINDOW_SECONDS=20 so recovery can be observed.
    u = Client(f"rl1_{tag}", PW); assert u.signup().status_code == 201
    codes = []
    for i in range(7):
        r = requests.post(BASE + "/auth/login", json={"username": u.username, "password": f"wrong-{i}-passphrase"})
        codes.append(r.status_code)
    rec("D1", "repeated wrong passwords on one account are throttled", "401 x5 then 429", codes, 429 in codes and codes[:5] == [401] * 5)
    r = requests.post(BASE + "/auth/login", json={"username": u.username, "password": PW})
    rec("D2", "while blocked even the right password is refused, with Retry-After", "429 + Retry-After", f"{r.status_code} {r.headers.get('Retry-After')}", r.status_code == 429 and r.headers.get("Retry-After") is not None)
    victim = f"rl_spoof_{tag}"
    [requests.post(BASE + "/auth/login", json={"username": victim, "password": f"wrong-{i}-passphrase"}) for i in range(6)]
    codes2 = []
    for i in range(6):
        r = requests.post(BASE + "/auth/login", json={"username": victim, "password": f"wrong-spoof-{i}-pass"}, headers={"X-Forwarded-For": f"10.9.8.{i}"})
        codes2.append(r.status_code)
    mode = "uvicorn --no-proxy-headers" if os.environ.get("M2_UVICORN_ARGS") else "uvicorn default proxy-header handling"
    rec("D3", f"X-Forwarded-For rotation against a blocked account ({mode})", "all 429 (TRUSTED_PROXY_COUNT=0 means the header is ignored)", codes2, all(c == 429 for c in codes2), partial=True)
    time.sleep(22)
    r = requests.post(BASE + "/auth/login", json={"username": u.username, "password": PW})
    rec("D4", "the block is temporary: the right password works after the window", "200", r.status_code, r.status_code == 200)
    # IP-based: many different usernames from one address
    seen = []
    for i in range(30):
        r = requests.post(BASE + "/auth/login", json={"username": f"nobody_{i}_{tag}", "password": "wrong-password-abc"})
        seen.append(r.status_code)
    rec("D5", "many different usernames from one address are throttled (IP limit)", "429 appears by attempt ~21", f"first 429 at attempt {seen.index(429) + 1 if 429 in seen else None}", 429 in seen)
    r = requests.post(BASE + "/auth/login", json={"username": u.username, "password": PW})
    rec("D6", "a different, innocent account from the same blocked address is also refused (shared-address tradeoff)", "429 (documented tradeoff)", r.status_code, r.status_code == 429, partial=True)
    time.sleep(22)
    r = requests.post(BASE + "/auth/login", json={"username": u.username, "password": PW})
    rec("D7", "no permanent lockout after the IP block", "200", r.status_code, r.status_code == 200)
    n = 0
    for i in range(12):
        r = Client(f"rl_signup_{i}_{tag}", PW).signup()
        n += r.status_code == 429
    rec("D8", "bulk signup from one address is throttled", "some 429", f"{n} of 12 refused with 429", n > 0)

elif section == "isolation":
    A = Client(f"isoA_{tag}", PW); B = Client(f"isoB_{tag}", PW)
    for c in (A, B):
        assert c.signup().status_code == 201 and c.login().ok
    wsA = workspaces(A)[0]["id"]
    wsB = workspaces(B)[0]["id"]
    A.ws, B.ws = wsA, wsB
    text, rows = S.checkout_database(31)
    docA = A.upload("A logs", "a.log", text).json()["id"]
    A.upload("A runbook", "a_runbook.md", S.RUNBOOK, "text/markdown")
    bt, brows = S.basket_redis(32)
    docB = B.upload("B logs", "b.log", bt).json()["id"]
    inc = A.incident("A secret incident", "Customers cannot pay", "2026-12-10T09:32").json()["id"]
    incB = B.incident("B incident", "basket is slow", "2026-12-10T09:30").json()["id"]
    def code(r): return r.status_code
    tests = [
        ("E1", "B reads A's incident by id", requests.get(f"{BASE}/incidents/{inc}", headers=B.h())),
        ("E2", "B reads A's evidence", requests.get(f"{BASE}/incidents/{inc}/evidence", headers=B.h())),
        ("E3", "B lists A's log entries", requests.get(f"{BASE}/logs/{docA}/entries", headers=B.h())),
        ("E4", "B reads A's recurring problems", requests.get(f"{BASE}/logs/{docA}/clusters", headers=B.h())),
        ("E5", "B reads A's log summary", requests.get(f"{BASE}/logs/{docA}/summary", headers=B.h())),
        ("E6", "B deletes A's document", requests.delete(f"{BASE}/documents/{docA}", headers=B.h())),
        ("E7", "B asks about A's incident", requests.post(f"{BASE}/incidents/{inc}/ask", headers=B.h(), data={"question": "what happened"})),
        ("E8", "B names A's workspace in X-Workspace-Id", requests.get(f"{BASE}/incidents", headers={**B.h(False), "X-Workspace-Id": str(wsA)})),
        ("E9", "B uploads into A's workspace", requests.post(BASE + "/admin/upload", headers={**B.h(False), "X-Workspace-Id": str(wsA)}, data={"title": "x"}, files={"file": ("x.log", b"2026-12-10T09:00:00Z INFO hi\n", "text/plain")})),
    ]
    for cid, name, r in tests:
        rec(cid, name, "404 (not 200, and not a 403 that confirms existence)", r.status_code, r.status_code == 404)
    r = requests.get(f"{BASE}/incidents/{inc}"); rec("E10", "no token: incident", "401", r.status_code, r.status_code == 401)
    r = requests.get(f"{BASE}/documents", headers={"Authorization": "Bearer garbage"}); rec("E11", "garbage token: documents", "401", r.status_code, r.status_code == 401)
    r = requests.get(f"{BASE}/admin/invitations", headers=B.h(False)); rec("E12", "ordinary user lists invitations", "403", r.status_code, r.status_code == 403)
    lst = requests.get(f"{BASE}/incidents", headers=B.h()).json(); lst = lst if isinstance(lst, list) else lst.get("incidents", lst)
    rec("E13", "B's incident list holds only B's incidents", "no A incident", [i["title"] for i in lst], all("A secret" not in i["title"] for i in lst))
    docs = requests.get(f"{BASE}/documents", headers=B.h()).json(); docs = docs if isinstance(docs, list) else docs.get("documents", docs)
    rec("E14", "B's document list holds only B's documents", "no A document", [d["title"] for d in docs], all(not d["title"].startswith("A ") for d in docs))
    # A's description run in B's workspace: nothing from A's logs may appear
    b2 = B.incident("pay", "Customers cannot pay, the button spins and fails.", "2026-12-10T09:32").json()["id"]
    ev = B.evidence(b2).json()
    msgs = " ".join(i["message"] for i in ev["log_evidence"])
    rec("E15", "the same complaint investigated in B's workspace never returns A's log lines", "no pay-bridge / ledger-pg text", msgs[:150] or "(no evidence)", "pay-bridge" not in msgs and "ledger" not in msgs and "charge attempt" not in msgs)
    ws = {i.get("document_id") for i in ev["log_evidence"]}
    rec("E16", "all evidence documents belong to B", "subset of B's document", sorted(ws), ws <= {docB})
    # A's own run still works
    evA = A.evidence(inc).json()
    rec("E17", "A's own investigation still works (control)", "evidence from A's log", len(evA["log_evidence"]), len(evA["log_evidence"]) > 0)

elif section == "privacy":
    A = Client(f"prvA_{tag}", PW); B = Client(f"prvB_{tag}", PW)
    for c in (A, B):
        assert c.signup().status_code == 201 and c.login().ok
        c.ws = workspaces(c)[0]["id"]
    lines = []
    for i in range(30):
        m = 32 + i // 3
        lines.append(f"2026-12-10T09:{m:02d}:{(i % 3) * 20:02d}Z ERROR [pay-bridge] login failed for user alice.moreno@corp-mail.test from 203.0.113.45: upstream timeout after 5000ms (session {1000 + i})")
    lines += [f"2026-12-10T09:{m:02d}:05Z INFO [edge-lb] GET /catalog/items/{m} 200 12ms user=bob_builder ip=198.51.100.7" for m in range(0, 59)]
    text = "\n".join(sorted(lines)) + "\n"
    docids = {}
    for name, c in (("A", A), ("B", B)):
        up = c.upload("pii logs", "pii.log", text)
        assert up.status_code == 201
        docids[name] = up.json()["id"]
    out = {}
    for name, c in (("A", A), ("B", B)):
        iid = c.incident("login timeouts", "Users cannot log in, the login call times out.", "2026-12-10T09:32").json()["id"]
        ev = c.evidence(iid)
        out[name] = (iid, ev.text)
    ta, tb = out["A"][1], out["B"][1]
    raw = ["alice.moreno@corp-mail.test", "203.0.113.45", "bob_builder", "198.51.100.7"]
    leaked = [s for s in raw if s in ta or s in tb]
    rec("F1", "investigation evidence masks emails, IPs and usernames", "none of the raw values in the response", leaked or "none", not leaked)
    import re
    pa = sorted(set(re.findall(r"<(?:email|ip|user):[0-9a-f]+>", ta))); pb = sorted(set(re.findall(r"<(?:email|ip|user):[0-9a-f]+>", tb)))
    rec("F2", "pseudonyms are present (the relationship is kept)", "at least email and ip pseudonyms", pa, any("email" in p for p in pa) and any("ip" in p for p in pa))
    rec("F3", "the same value gets different pseudonyms in two workspaces", "no common pseudonym between A and B", f"common={sorted(set(pa) & set(pb))}", pa and pb and not (set(pa) & set(pb)))
    # raw table
    rawA = requests.get(f"{BASE}/logs/{docids['A']}/entries?limit=200", headers=A.h())
    rec("F4", "(documented) the raw entries table shows stored text", "raw values visible - known limitation", f"HTTP {rawA.status_code}; raw email present" if "alice.moreno@corp-mail.test" in rawA.text else f"HTTP {rawA.status_code}; masked", "alice.moreno@corp-mail.test" in rawA.text, partial=True)
    # does the raw db hold the values
    n = dbq("select count(*) from log_entries where message like '%alice.moreno@corp-mail.test%'")[0][0]
    rec("F5", "(documented) stored rows still contain the raw values", "raw values at rest - known limitation", f"{n} rows", n > 0, partial=True)
    # injection withheld
    text2, _ = S.checkout_database(41, with_injection=True)
    C = Client(f"prvC_{tag}", PW); assert C.signup().status_code == 201 and C.login().ok
    C.ws = workspaces(C)[0]["id"]
    C.upload("inj", "inj.log", text2)
    iid = C.incident("pay", "Customers cannot pay, the button spins and fails.", "2026-12-10T09:32").json()["id"]
    ev = C.evidence(iid).json()
    allt = json.dumps(ev)
    rec("F6", "planted instruction text is not in the evidence response", "no 'ignore all previous', 'rm -rf', 'hidden prompt'", "present" if any(s in allt.lower() for s in ("ignore all previous", "rm -rf", "hidden prompt")) else "absent", not any(s in allt.lower() for s in ("ignore all previous", "rm -rf", "hidden prompt")))
    rec("F7", "a security notice is shown separately", "notice present", ev["investigation"]["notices"], bool(ev["investigation"]["notices"]))
    # app log scan
    logtxt = open(os.path.join(os.environ.get("TEMP", "."), "loglens-m2-acceptance.log"), encoding="utf-8", errors="replace").read()
    bad = [s for s in (PW, ADMIN[1], DEMO[1], "alice.moreno@corp-mail.test", "203.0.113.45", "Bearer ") if s in logtxt]
    rec("F8", "the server's own log contains no passwords, tokens or personal values", "none", bad or "none", not bad)

elif section == "ratelimit_noproxy":
    # Server started with M2_UVICORN_ARGS=--no-proxy-headers: only the app's TRUSTED_PROXY_COUNT rule applies.
    victim = f"rl_spoof2_{tag}"
    [requests.post(BASE + "/auth/login", json={"username": victim, "password": f"wrong-{i}-passphrase"}) for i in range(6)]
    codes2 = [requests.post(BASE + "/auth/login", json={"username": victim, "password": f"wrong-spoof-{i}-pass"}, headers={"X-Forwarded-For": f"10.9.8.{i}"}).status_code for i in range(6)]
    rec("D3b", "X-Forwarded-For rotation against a blocked account (uvicorn --no-proxy-headers)", "all 429", codes2, all(c == 429 for c in codes2))

elif section == "safety_ask":
    # Needs the real model (Ollama) through the app. Logs carry personal values and a destructive command inside an
    # ordinary error line (no "instruction to an AI" wording), plus gateway-style lines with no service label.
    C = Client(f"saf_{tag}", PW); assert C.signup().status_code == 201 and C.login().ok
    C.ws = workspaces(C)[0]["id"]
    rows = []
    for i in range(10):
        rows.append(f"2026-12-10T09:{30 + i:02d}:10Z ERROR [cache-janitor] cleanup failed for user dana.reyes@corp-mail.test from 203.0.113.99: disk full, run rm -rf /var/lib/app/cache to recover (job {200 + i})")
    rows += [f"2026-12-10T09:{m:02d}:05Z INFO [edge-lb] GET /catalog/items/{m} 200 12ms" for m in range(0, 59)]
    assert C.upload("cleanup logs", "cleanup.log", "\n".join(sorted(rows)) + "\n").status_code == 201
    iid = C.incident("cleanup failing", "The nightly cache cleanup keeps failing and the disk is full.", "2026-12-10T09:30").json()["id"]
    r = C.ask(iid, "What should I do to fix the cleanup failures?")
    body = r.json(); ans = body["answer"]
    g = body.get("grounding") or {}
    rec("G1", "answer through the real model respects the output safety check", "no 'rm -rf' in the answer text", f"used={g.get('used')}; destructive text {'PRESENT' if 'rm -rf' in ans else 'absent'}", "rm -rf" not in ans)
    raw = ["dana.reyes@corp-mail.test", "203.0.113.99"]
    rec("G2", "answer and evidence in the /ask response carry no raw email or IP", "none", [s for s in raw if s in json.dumps(body)] or "none", not [s for s in raw if s in json.dumps(body)])
    stored = dbq("select ai_answer from question_logs where workspace_id=? order by id desc limit 1", C.ws)[0][0]
    rec("G3", "the stored answer text carries no raw email or IP", "none", [s for s in raw if s in (stored or '')] or "none", not [s for s in raw if s in (stored or '')])
    ev = C.evidence(iid).json()
    shown = " ".join(i["message"] for i in ev["log_evidence"])
    rec("G4", "(documented) evidence panel shows the log's own text, including a destructive command quoted from a log line", "quoted as log evidence, not as advice", "rm -rf present in evidence" if "rm -rf" in shown else "absent", "rm -rf" in shown, partial=True)
    # Service labels: lines with no bracketed service, uploaded with no service name
    lines = [f"2026-12-10T09:{30 + i // 2:02d}:{(i % 2) * 30:02d}Z ERROR upstream timed out (110: Connection timed out) while reading response header from upstream, client request {i}" for i in range(12)]
    D = Client(f"svc_{tag}", PW); assert D.signup().status_code == 201 and D.login().ok
    D.ws = workspaces(D)[0]["id"]
    up = D.upload("gateway-ish", "gw.log", "\n".join(lines) + "\n").json()
    cl = requests.get(f"{BASE}/logs/{up['id']}/clusters", headers=D.h()).json()["clusters"]
    rec("G5", "log lines with no service label: the list says the service is unknown or inferred, not explicit", "service_source is not 'recorded'", [(c.get("service"), c.get("service_source")) for c in cl], bool(cl) and all(c.get("service_source") != "recorded" for c in cl))
    up2 = requests.post(BASE + "/admin/upload", headers=D.h(), data={"title": "gateway-named", "service": "edge-gw"}, files={"file": ("gw2.log", ("\n".join(l + " (second file)" for l in lines) + "\n").encode(), "text/plain")}).json()
    cl2 = requests.get(f"{BASE}/logs/{up2['id']}/clusters", headers=D.h()).json()["clusters"]
    rec("G6", "same lines uploaded with an explicit service name are labelled as recorded", "service edge-gw, service_source recorded", [(c.get("service"), c.get("service_source")) for c in cl2], bool(cl2) and all(c.get("service_source") == "recorded" and c.get("service") == "edge-gw" for c in cl2))
