"""
Choose the ranking weights on development data, and check them on a second
development set. Held-out data is never read here.

    python evaluation/tune_weights.py datasets/medium-dev-s1 datasets/medium-dev-s2

The grid is small on purpose: every extra setting is another chance to fit the
quirks of 12 synthetic incidents. Objective: mean of P@5 over both modes, then
MRR as the tie-break. The result is a starting point to adopt, not evidence of
production accuracy.
"""
import itertools
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from evaluation import harness, metrics  # noqa: E402
from evaluation.eval_retrieval import NOTICE_DELAY, describe, load_truth, parse_time, score  # noqa: E402

import investigation  # noqa: E402
import models  # noqa: E402

GRID = {
    "text": [0.4, 0.6],
    "temporal": [0.1, 0.2, 0.3],
    "service": [0.05, 0.1],
    "novelty": [0.05],
    "gate": [0.5, 1.0],
    "scale": [1.5, 3.0, 5.0],
}


def prepare(dataset):
    incidents, labels = load_truth(dataset)
    with open(os.path.join(dataset, "inputs", "manifest.json"), encoding="utf-8") as handle:
        manifest = json.load(handle)
    directory = harness.temporary_directory()
    loaded = harness.Loaded(directory)
    loaded.upload(dataset, manifest)
    cases = []
    for truth in incidents:
        if not truth["relevant_template_ids"]:
            continue
        for mode in ("text", "timed"):
            started = None
            if mode == "timed":
                started = (parse_time(truth["window"]["start"]) + NOTICE_DELAY).isoformat().replace("+00:00", "Z")
            cases.append((truth, loaded.create_incident(truth["title"], truth["description"], started)))
    return loaded, directory, cases, labels


def evaluate(loaded, cases, labels):
    values = []
    with loaded.sessions() as db:
        for truth, incident_id in cases:
            found = investigation.investigate(db, db.get(models.Incident, incident_id), "", 5)
            ids = [item["entry_id"] for item in found.items]
            scored = score(ids, found.strength, truth, describe(db, ids, labels))
            values.append((scored["p5"], scored["rr"]))
    return metrics.mean(v[0] for v in values), metrics.mean(v[1] for v in values)


def apply(config):
    investigation.WEIGHTS.update(
        text=config["text"], temporal=config["temporal"], service=config["service"], novelty=config["novelty"]
    )
    investigation.GATE_BASE = config["gate"]
    investigation.TEXT_SCALE = config["scale"]


def main():
    first, second = sys.argv[1], sys.argv[2]
    loaded, directory, cases, labels = prepare(first)
    results = []
    names = list(GRID)
    try:
        for combo in itertools.product(*GRID.values()):
            config = dict(zip(names, combo))
            apply(config)
            results.append((evaluate(loaded, cases, labels), config))
    finally:
        loaded.close()
        shutil.rmtree(directory, ignore_errors=True)
    results.sort(key=lambda r: (-r[0][0], -r[0][1]))
    print(f"{len(results)} configurations on {os.path.basename(first)}; best 8:")
    for (p5, rr), config in results[:8]:
        print(f"  P@5 {p5:.3f} MRR {rr:.3f} {config}")
    default = {"text": 0.40, "temporal": 0.25, "service": 0.10, "novelty": 0.10, "gate": 0.5, "scale": 1.5}
    apply(default)

    loaded, directory, cases, labels = prepare(second)
    try:
        print(f"check on {os.path.basename(second)}:")
        apply(default)
        print("  current defaults ", evaluate(loaded, cases, labels))
        for (_, config) in results[:3]:
            apply(config)
            print("  ", config, evaluate(loaded, cases, labels))
    finally:
        loaded.close()
        shutil.rmtree(directory, ignore_errors=True)


if __name__ == "__main__":
    main()
