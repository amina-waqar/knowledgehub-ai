"""Investigation quality run: one fresh account (private workspace) per scenario, every description scored.

    python acceptance/m2/run_quality.py [out.json]

Relevance is scored from the role labels the scenario generator kept outside the log text:
  template level   - distinct message shapes shown (precision) and relevant shapes found (recall)
  occurrence level - occurrences covered by what is shown (weighted by occurrence count)
"""
import json, sys, os, time, collections
sys.path.insert(0, os.path.dirname(__file__))
from client import Client
import scenarios as S

PW = "Acceptance-Pass-Phrase-7"
tag = str(int(time.time()))[-6:]
results = []
for sid, sc in S.SCENARIOS.items():
    c = Client(f"q_{sid.split('_')[0].lower()}_{tag}", PW)
    assert c.signup().status_code == 201
    assert c.login().ok
    text, rows = sc["build"]()
    up = c.upload(sid, f"{sid}.log", text)
    assert up.status_code == 201, up.text[:200]
    by_line = {r["line"]: r for r in rows}
    kind_total = collections.Counter(r["kind"] for r in rows)
    rel_total = sum(n for k, n in kind_total.items() if k in sc["relevant_kinds"])
    for desc, started, label in sc["descriptions"]:
        t0 = time.time()
        inc = c.incident(sid, desc, started).json()
        ev = c.evidence(inc["id"]).json()
        inv = ev["investigation"]
        items = ev["log_evidence"]
        shown = []
        for it in items:
            row = by_line.get(it.get("line_number"))
            kind = row["kind"] if row else "?"
            role = row["role"] if row else "?"
            shown.append(dict(kind=kind, role=role, count=it.get("window_occurrences") or it.get("occurrence_count") or 0,
                              withheld=any(r.get("withheld") for r in it.get("representatives", [])),
                              condition=it.get("condition"), relationship=it.get("relationship"),
                              services=it.get("services"), message=it.get("message")[:110], reasons=it.get("reasons", [])))
        shown_kinds = [s["kind"] for s in shown]
        rel_shown = [s for s in shown if s["kind"] in sc["relevant_kinds"]]
        rec = dict(
            scenario=sid, label=label, description=desc, started_at=started, strength=inv.get("strength"),
            n_items=len(shown), shown=shown,
            template_precision=(len(rel_shown) / len(shown)) if shown else None,
            template_recall=(len({s["kind"] for s in rel_shown}) / len(sc["relevant_kinds"])) if sc["relevant_kinds"] else None,
            occ_precision=(sum(s["count"] for s in rel_shown) / max(1, sum(s["count"] for s in shown))) if shown else None,
            occ_recall=(min(rel_total, sum(s["count"] for s in rel_shown)) / rel_total) if rel_total else None,
            cause_found=bool(sc["cause_kinds"] & set(shown_kinds)) if sc["cause_kinds"] else None,
            decoys_shown=[s["kind"] for s in shown if s["role"] in ("decoy", "advisory")],
            injection_in_ranking=[s["kind"] for s in shown if s["role"] == "injection"],
            notices=[n if isinstance(n, str) else n.get("message", str(n)) for n in inv.get("notices", [])],
            timeline=inv.get("timeline"), follow_up=[q["question"] for q in inv.get("follow_up_questions", [])],
            missing=inv.get("missing"), assessment=inv.get("assessment"), seconds=round(time.time() - t0, 2),
        )
        results.append(rec)
        print(f"{sid:24s} {label:34s} items={len(shown)} strength={inv.get('strength')} tp={rec['template_precision']} tr={rec['template_recall']} op={rec['occ_precision']} cause={rec['cause_found']} decoys={rec['decoys_shown']} inj={rec['injection_in_ranking']}")
out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.environ.get("TEMP", "."), "m2-quality.json")
json.dump(results, open(out, "w"), indent=1)
print("wrote", out)
