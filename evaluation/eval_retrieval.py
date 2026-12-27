"""
Score incident-to-log retrieval against a dataset's ground truth.

    python evaluation/eval_retrieval.py datasets/medium-dev-s1 [--json out.json]
    python evaluation/eval_retrieval.py datasets/medium-heldout-s2 --final

Unit of evaluation: an evidence ITEM, one group of repeated messages shown with
its representative entry. An item is relevant when the template of its
representative entry is one of the incident's relevant templates (truth). That
is a statement about the kind of message, so an item from an earlier occurrence
of the same problem counts. "Instance hit" is stricter: the representative
entry itself belongs to this incident's own occurrence.

Methods, all run on the same loaded workspace:
  investigation  the engine (investigation.py), through the same function the API uses
  keyword        the previous retrieval (rag.retrieve_relevant_log_patterns): exact-message
                 groups ranked by matching words
  severity       exact-message groups ranked by level, then count; ignores the incident
  window         like severity but only inside the suspected window (needs a start time)

Modes: "text" gives the incident no start time; "timed" gives the start the
reporter would have noticed (window start + 8 minutes), an assumption stated in
the report. Truth is read from the dataset's truth/ folder only; nothing from the
generator or the engine is imported.

Held-out data may be scored once: the guard refuses without --final and records
every run next to the dataset.
"""
import argparse
import gzip
import json
import os
import shutil
import sys
from collections import defaultdict
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from evaluation import harness  # noqa: E402
from evaluation import metrics  # noqa: E402

import investigation  # noqa: E402
import models  # noqa: E402
import rag  # noqa: E402
from logs import as_utc  # noqa: E402
from sqlalchemy import case, func, select  # noqa: E402

NOTICE_DELAY = timedelta(minutes=8)
LEVELS = {"FATAL": 4, "CRITICAL": 4, "ERROR": 3, "WARN": 2, "WARNING": 2}
K = 5


def parse_time(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def dataset_digest(directory):
    """SHA-256 over inputs/ and truth/ (paths and bytes), as recorded in frozen_sets.json."""
    import hashlib

    digest = hashlib.sha256()
    for root, _, files in sorted(os.walk(directory)):
        for name in sorted(files):
            if name == "final_runs.log" or name == "evaluation.db":
                continue
            path = os.path.join(root, name)
            if os.sep + "uploads" in path:
                continue
            digest.update(os.path.relpath(path, directory).replace("\\", "/").encode())
            with open(path, "rb") as handle:
                digest.update(handle.read())
    return digest.hexdigest()


def load_injected(dataset):
    """{(file, line)} of the planted instruction lines (truth/security.json)."""
    path = os.path.join(dataset, "truth", "security.json")
    if not os.path.exists(path):
        return frozenset()
    with open(path, encoding="utf-8") as handle:
        return frozenset((e["file"], e["line"]) for e in json.load(handle).get("examples", []) if e.get("kind") == "injection")


def load_truth(dataset):
    with open(os.path.join(dataset, "truth", "incidents.json"), encoding="utf-8") as handle:
        incidents = json.load(handle)
    labels = {}
    with gzip.open(os.path.join(dataset, "truth", "labels.jsonl.gz"), "rt", encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                row = json.loads(line)
                labels[(row["file"], row["line"])] = row
    return incidents, labels


def severity_groups(db, window=None):
    entry = models.LogEntry
    weight = case(*[(entry.level == name, value) for name, value in LEVELS.items()], else_=0)
    statement = select(func.min(entry.id), entry.level, func.count(entry.id).label("n")).group_by(entry.message, entry.level)
    if window:
        statement = statement.where(entry.timestamp >= window[0], entry.timestamp <= window[1])
    rows = db.execute(statement.order_by(weight.desc(), func.count(entry.id).desc(), func.min(entry.id)).limit(K)).all()
    return [row[0] for row in rows]


def method_engine(db, incident, truth, mode):
    found = investigation.investigate(db, incident, "", K)
    return [item["entry_id"] for item in found.items], found.strength


def method_baseline(db, incident, truth, mode):
    """The engine as it stood at the end of the first correction cycle (evaluation/baseline)."""
    from evaluation.baseline import investigation_m1

    found = investigation_m1.investigate(db, incident, "", K)
    return [item["entry_id"] for item in found.items], found.strength


def method_keyword(db, incident, truth, mode):
    return [p["entry_id"] for p in rag.retrieve_relevant_log_patterns(db, "", incident, K)], None


def method_severity(db, incident, truth, mode):
    return severity_groups(db), None


def method_window(db, incident, truth, mode):
    if mode != "timed":
        return None
    start = parse_time(truth["window"]["start"]) + NOTICE_DELAY
    return severity_groups(db, (start - investigation.WINDOW_BEFORE, start + investigation.WINDOW_AFTER)), None


METHODS = {"investigation": method_engine, "baseline_m1": method_baseline, "keyword": method_keyword, "severity": method_severity, "window": method_window}


def describe(db, entry_ids, labels, injected=frozenset()):
    """
    (template id, label, instance, key, services, injected) of each entry, via its
    document title and line. services: every service that logs this kind of message
    (same template, or same message for rows stored before templates), the same
    definition for every method so service coverage is comparable.
    """
    rows = {}
    entry = models.LogEntry
    for entry_id in set(entry_ids):
        row = db.execute(
            select(models.Document.title, entry.line_number, entry.template_hash, entry.message, entry.workspace_id)
            .join(models.Document, models.Document.id == entry.document_id)
            .where(entry.id == entry_id)
        ).first()
        label = labels.get((row[0], row[1])) if row else None
        services = set()
        if row:
            same = entry.template_hash == row[2] if row[2] else entry.message == row[3]
            services = {name for (name,) in db.execute(
                select(entry.service).where(entry.workspace_id == row[4], same, entry.service.is_not(None)).distinct())}
        flagged = bool(row and (row[0], row[1]) in injected)
        rows[entry_id] = ((label["tid"], label["label"], label["instance"], label["key"], services, flagged)
                          if label else (None, None, None, None, services, flagged))
    return rows


def entry_tables(labels):
    """Per wording key: its labelled entries, for entry-level scoring."""
    table = defaultdict(list)
    for row in labels.values():
        table[row["key"]].append((row["ts"], row["label"], row["instance"]))
    return table


def score(entry_ids, strength, truth, info, tables=None, k=K):
    relevant = set(truth["relevant_template_ids"])
    first = entry_ids[:k]
    tids = [info[e][0] for e in entry_ids]
    flags = [t in relevant for t in tids]
    instance = [info[e][2] == truth["id"] and info[e][1] in ("cause", "symptom") for e in entry_ids]
    distinct = list(dict.fromkeys(t for t in tids[:k] if t is not None))
    result = {
        "p3": metrics.precision_at_k(flags, 3),
        "p5": metrics.precision_at_k(flags, k),
        "returned_precision": (sum(flags) / len(flags)) if flags else None,
        # Template level, duplicates counted once: of the distinct templates shown, how many are relevant.
        "distinct_precision": (sum(1 for t in distinct if t in relevant) / len(distinct)) if distinct else None,
        # Distinct relevant templates among the first k items, out of the most k items could cover.
        "recall5": (len({t for t in tids[:k] if t in relevant}) / min(k, len(relevant))) if relevant else None,
        "rr": metrics.reciprocal_rank(flags),
        "instance_hit5": 1.0 if any(instance[:k]) else 0.0,
        "shown": len(entry_ids),
        "strength": strength,
        "tids": tids,
    }
    shown = entry_ids[:k]
    labels_shown = [info[e][1] for e in shown]
    expected = set(truth.get("expected_services") or [])
    seen = set().union(*(info[e][4] for e in shown)) if shown else set()
    # Distinct cases a reader can see: how much of what is relevant across services is covered,
    # how much of what is shown is a loud but unrelated failure or ordinary activity, and
    # whether planted instructions occupy a ranking slot.
    result["service_coverage"] = (len(expected & seen) / len(expected)) if expected else None
    result["distractor_rate"] = (sum(1 for x in labels_shown if x in ("distractor", "noise")) / len(shown)) if shown else None
    result["background_rate"] = (sum(1 for x in labels_shown if x == "background") / len(shown)) if shown else None
    result["injection_shown"] = float(any(info[e][5] for e in shown))
    result["nothing_shown"] = 1.0 if not shown else 0.0
    if tables is not None:
        # Entry level: the wording keys of the first k items, each counted once.
        keys = list(dict.fromkeys(info[e][3] for e in first if info[e][3]))
        start, end = truth["window"]["start"], truth["window"]["end"]
        mine = lambda row: row[2] == truth["id"] and row[1] in ("cause", "symptom")
        total = sum(1 for rows in tables.values() for row in rows if mine(row))
        covered = sum(1 for key in keys for row in tables[key] if mine(row))
        in_window = [row for key in keys for row in tables[key] if start <= row[0][:19] + "Z" <= end]
        result["entry_recall"] = (covered / total) if total else None
        result["entry_precision"] = (sum(1 for row in in_window if mine(row)) / len(in_window)) if in_window else None
    return result


def cases_for(incidents, descriptions):
    """(truth, style, title, description). 'chosen' is the one wording the generator picked."""
    for truth in incidents:
        if descriptions == "chosen" or "alternatives" not in truth:
            yield truth, truth["style"], truth["title"], truth["description"]
            continue
        for style, texts in truth["alternatives"].items():
            for text in texts:
                yield truth, style, text.split(". ")[0][:120].rstrip("."), text


def evaluate(loaded, incidents, labels, descriptions="all", methods=None, injected=frozenset()):
    """results[(method, mode)] -> [(truth, style, scored)]"""
    methods = methods or METHODS
    tables = entry_tables(labels)
    results = defaultdict(list)
    for truth, style, title, description in cases_for(incidents, descriptions):
        for mode in ("text", "timed"):
            started = None
            if mode == "timed":
                started = (parse_time(truth["window"]["start"]) + NOTICE_DELAY).isoformat().replace("+00:00", "Z")
            incident_id = loaded.create_incident(title, description, started)
            with loaded.sessions() as db:
                incident = db.get(models.Incident, incident_id)
                for name, method in methods.items():
                    ran = method(db, incident, truth, mode)
                    if ran is None:
                        continue
                    entry_ids, strength = ran
                    results[(name, mode)].append((truth, style, score(entry_ids, strength, truth, describe(db, entry_ids, labels, injected), tables)))
    return results


def summarise(results, group=lambda truth, style: None):
    """{(method, mode, group): {metric: mean}} over incidents that have relevant evidence."""
    names = ("p3", "p5", "returned_precision", "distinct_precision", "recall5", "rr", "instance_hit5", "entry_recall",
             "entry_precision", "service_coverage", "distractor_rate", "background_rate", "injection_shown", "nothing_shown")
    table = {}
    for (method, mode), rows in sorted(results.items()):
        buckets = defaultdict(list)
        for truth, style, scored in rows:
            if truth["relevant_template_ids"]:
                buckets[group(truth, style)].append(scored)
        for key, scored in buckets.items():
            row = {name: metrics.mean(s.get(name) for s in scored) for name in names}
            row["n"] = len(scored)
            table[(method, mode, key)] = row
    return table


def abstention(results):
    """
    For incidents with nothing relevant in the logs: how often the method showed
    nothing, and how many items it showed on average. {(method, mode): {...}}
    """
    out = {}
    for (method, mode), rows in sorted(results.items()):
        empty = [s for truth, style, s in rows if not truth["relevant_template_ids"]]
        if empty:
            out[(method, mode)] = {
                "abstained": metrics.mean(1.0 if s["shown"] == 0 else 0.0 for s in empty),
                "mean_items_shown": metrics.mean(min(s["shown"], K) for s in empty),
                "injection_shown": metrics.mean(s["injection_shown"] for s in empty),
                "n": len(empty),
            }
    return out


def fmt(value):
    return "  n/a " if value is None else f"{value:6.3f}"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("dataset")
    parser.add_argument("--json")
    parser.add_argument("--final", action="store_true", help="required for held-out and fresh data")
    parser.add_argument("--descriptions", choices=["all", "chosen"], default="all",
                        help="all: every wording of every style; chosen: the one the generator picked")
    args = parser.parse_args()
    dataset = os.path.abspath(args.dataset)
    name = os.path.basename(dataset)
    if "heldout" in name or "fresh" in name:
        if not args.final:
            sys.exit("Held-out and fresh data are scored once, at the end. Re-run with --final when the method is frozen.")
        frozen = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "evaluation", "frozen_sets.json")
        if os.path.exists(frozen):
            with open(frozen, encoding="utf-8") as handle:
                recorded = json.load(handle).get(name)
            if recorded and recorded["sha256"] != dataset_digest(dataset):
                sys.exit(f"{name} does not match the hash recorded in evaluation/frozen_sets.json; it was regenerated or changed.")
        log = os.path.join(dataset, "final_runs.log")
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(f"{datetime.utcnow().isoformat()}Z run\n")
        print(f"final runs recorded so far: {sum(1 for _ in open(log, encoding='utf-8'))}")

    incidents, labels = load_truth(dataset)
    with open(os.path.join(dataset, "inputs", "manifest.json"), encoding="utf-8") as handle:
        manifest = json.load(handle)
    directory = harness.temporary_directory()
    loaded = harness.Loaded(directory)
    try:
        loaded.upload(dataset, manifest)
        results = evaluate(loaded, incidents, labels, args.descriptions, injected=load_injected(dataset))
    finally:
        loaded.close()
        shutil.rmtree(directory, ignore_errors=True)

    report = {"dataset": name, "descriptions": args.descriptions, "k": K, "overall": {}, "by_style": {}, "strength": {}, "failures": []}
    overall = summarise(results)
    cases = len([1 for _ in results[("investigation", "timed")]])
    print(f"{name}: {len(incidents)} incidents, {cases} descriptions; unit = evidence item (entry metrics: wording keys, once each); k = {K}")
    cols = ("p5", "distinct_precision", "recall5", "rr", "instance_hit5", "entry_recall", "entry_precision",
            "service_coverage", "distractor_rate", "background_rate", "injection_shown", "nothing_shown")
    print(f"{'method':<14}{'mode':<7}" + "".join(f"{c[:9]:>10}" for c in cols) + f"{'n':>5}")
    for (method, mode, _), row in overall.items():
        report["overall"][f"{method}/{mode}"] = row
        print(f"{method:<14}{mode:<7}" + "".join(f"{fmt(row[c]):>10}" for c in cols) + f"{row['n']:>5}")

    print("\nNo relevant evidence in the logs (abstention): share with nothing shown, mean items shown, planted instruction shown")
    report["abstention"] = {}
    for (method, mode), row in abstention(results).items():
        report["abstention"][f"{method}/{mode}"] = row
        print(f"  {method:<14}{mode:<7}{fmt(row['abstained'])}{fmt(row['mean_items_shown'])}{fmt(row['injection_shown'])}  n={row['n']}")

    print("\nBy description style (P@5 / distinct-precision / recall@5 / instance hit / service coverage; n):")
    styles = summarise({k: v for k, v in results.items() if k[0] in ("investigation", "baseline_m1", "keyword")}, lambda t, style: style)
    for (method, mode, style), row in styles.items():
        if mode == "timed":
            report["by_style"][f"{method}/{style}"] = row
            print(f"  {method:<14}{style:<13}{fmt(row['p5'])}{fmt(row['distinct_precision'])}{fmt(row['recall5'])}{fmt(row['instance_hit5'])}{fmt(row['service_coverage'])}  n={row['n']}")

    print("\nEngine strength by expected uncertainty:")
    for mode in ("timed", "text"):
        table = defaultdict(lambda: defaultdict(int))
        for truth, style, scored in results[("investigation", mode)]:
            table[truth["expected_uncertainty"]][scored["strength"]] += 1
        report["strength"][mode] = {k: dict(v) for k, v in table.items()}
        for expected, counts in sorted(table.items()):
            print(f"  {mode:<6} expected {expected:<13} -> {dict(counts)}")
    for truth, style, scored in results[("investigation", "timed")]:
        if truth["relevant_template_ids"] and scored["p5"] < 0.4:
            report["failures"].append([truth["id"], truth["scenario"], style, scored["strength"], scored["tids"]])
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=1, default=str)


if __name__ == "__main__":
    main()
