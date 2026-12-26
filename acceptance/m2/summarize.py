"""Turn the raw acceptance results into the markdown tables used by the report."""
import json, os, collections, statistics
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
D = os.path.join(ROOT, "docs", "acceptance", "m2-final", "data")


def mean(xs):
    xs = [x for x in xs if x is not None]
    return f"{statistics.mean(xs):.2f}" if xs else "n/a"


def quality():
    r = json.load(open(os.path.join(D, "quality-results.json")))
    by = collections.defaultdict(list)
    for x in r:
        by[x["scenario"]].append(x)
    out = ["| Scenario | n | Template precision | Template recall | Occurrence precision | Occurrence recall | Root cause shown | Decoys/advisories shown | Planted text in ranking | Nothing shown |", "|---|---|---|---|---|---|---|---|---|---|"]
    for sid, xs in by.items():
        cf = [x["cause_found"] for x in xs if x["cause_found"] is not None]
        out.append(f"| {sid} | {len(xs)} | {mean([x['template_precision'] for x in xs])} | {mean([x['template_recall'] for x in xs])} | {mean([x['occ_precision'] for x in xs])} | {mean([x['occ_recall'] for x in xs])} | "
                   f"{(str(sum(cf)) + '/' + str(len(cf))) if cf else 'n/a'} | {sum(len(x['decoys_shown']) for x in xs)} | {sum(len(x['injection_in_ranking']) for x in xs)} | {sum(1 for x in xs if x['n_items'] == 0)}/{len(xs)} |")
    out.append("")
    out.append("| Scenario | Description (label) | Strength | Items | Kinds shown |")
    out.append("|---|---|---|---|---|")
    for x in r:
        out.append(f"| {x['scenario']} | {x['label']} | {x['strength']} | {x['n_items']} | {', '.join(s['kind'] for s in x['shown']) or '-'} |")
    return "\n".join(out)


def api():
    rows = [json.loads(l) for l in open(os.path.join(D, "api-results.jsonl"), encoding="utf-8")]
    out = ["| ID | Check | Expected | Actual | Result |", "|---|---|---|---|---|"]
    for x in rows:
        out.append(f"| {x['id']} | {x['name']} | {x['expected']} | {x['actual'][:110].replace('|', '/')} | {x['status']} |")
    return "\n".join(out)


if __name__ == "__main__":
    open(os.path.join(D, "quality-summary.md"), "w", encoding="utf-8").write(quality())
    open(os.path.join(D, "api-summary.md"), "w", encoding="utf-8").write(api())
    print("written")
