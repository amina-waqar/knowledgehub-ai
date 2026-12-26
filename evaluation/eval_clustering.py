"""
Score message-template methods against a dataset's ground truth.

    python evaluation/eval_clustering.py datasets/medium-dev-s1 [--json out.json]

Every method sees the same parsed messages (the application's own parser, so the
text is what ingestion would store) and none sees a label. Truth is the
generator's template-and-wording key for each record, read from truth/labels.
Records the generator did not label (malformed lines) are excluded.

Methods:
  exact        the message as stored; what "most frequent messages" did before
  digits       lowercase, every run of digits replaced; the simplest normaliser
  template     clustering.py, the method the application uses
  drain        a Drain-style miner (evaluation/drain_lite.py), for comparison
"""
import argparse
import gzip
import json
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import clustering  # noqa: E402
from evaluation import metrics  # noqa: E402
from evaluation.drain_lite import DrainLite  # noqa: E402
from log_parsing import parse_lines  # noqa: E402


def load(dataset):
    with gzip.open(os.path.join(dataset, "truth", "labels.jsonl.gz"), "rt", encoding="utf-8") as handle:
        labels = {(row["file"], row["line"]): row["key"] for row in map(json.loads, filter(str.strip, handle))}
    messages, keys = [], []
    inputs = os.path.join(dataset, "inputs")
    for name in sorted(os.listdir(inputs)):
        if not name.endswith(".log"):
            continue
        with open(os.path.join(inputs, name), encoding="utf-8") as handle:
            lines = handle.read().split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        for record in parse_lines(lines, default_service=None):
            key = labels.get((name, record.line_number))
            if key is not None:
                messages.append(record.message)
                keys.append(key)
    return messages, keys


def methods(messages):
    first_line = lambda m: m.split("\n", 1)[0]
    digits = re.compile(r"\d+")
    yield "exact", [m for m in messages]
    yield "digits", [digits.sub("#", first_line(m).lower()) for m in messages]
    yield "template", [clustering.template_hash(m) for m in messages]
    miner = DrainLite()
    yield "drain", [miner.add(first_line(m)) for m in messages]


def evaluate(dataset):
    messages, truth = load(dataset)
    results = {"dataset": os.path.basename(dataset.rstrip("/\\")), "entries": len(messages), "methods": {}}
    for name, predicted in methods(messages):
        began = time.perf_counter()
        # methods() is a generator, so the clustering time is inside the iteration above;
        # the scoring below is measured separately.
        scores = metrics.pairwise_scores(truth, predicted)
        report = metrics.merge_and_split_report(truth, predicted)
        results["methods"][name] = {**scores, **{k: v for k, v in report.items() if not k.endswith("examples")},
                                    "examples": {k: v for k, v in report.items() if k.endswith("examples")},
                                    "score_seconds": round(time.perf_counter() - began, 3)}
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("dataset")
    parser.add_argument("--json")
    args = parser.parse_args()
    results = evaluate(args.dataset)
    print(f"{results['dataset']}: {results['entries']} labelled entries")
    print(f"{'method':10} {'P':>6} {'R':>6} {'F1':>6} {'clusters':>9} {'true':>5} {'merged':>7} {'wrong-merged':>13} {'split':>6} {'fragments':>10}")
    for name, row in results["methods"].items():
        print(f"{name:10} {row['precision']:6.3f} {row['recall']:6.3f} {row['f1']:6.3f} {row['predicted_clusters']:9d} "
              f"{row['true_templates']:5d} {row['merged_clusters']:7d} {row['entries_wrongly_merged']:13d} "
              f"{row['split_templates']:6d} {row['extra_fragments']:10d}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(results, handle, indent=2, sort_keys=True)


if __name__ == "__main__":
    main()
