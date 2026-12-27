"""
Evaluation metrics. Pure functions of labels and predictions: nothing here
imports the application, the generator or the investigation engine, so a metric
cannot be influenced by the code it judges.

Clustering is scored from a contingency table (how many entries share each
predicted cluster and each true template), so the cost is linear in the number
of entries and no pair is ever enumerated.

Retrieval is scored over *evidence items*. An item is one thing the system would
show or send to the model: a cluster, with the log entries chosen to represent
it. An item is relevant if its representative entries are relevant. Precision@k
counts items (repeated items count against it); recall@k counts distinct true
templates covered by the first k items, so showing one problem five times cannot
raise recall. Entry-level counts are never mixed into either.
"""
import math
from collections import Counter, defaultdict
from typing import Hashable, Iterable, Optional, Sequence


def _pairs(n: int) -> int:
    return n * (n - 1) // 2


def contingency(truth: Sequence[Hashable], predicted: Sequence[Hashable]):
    if len(truth) != len(predicted):
        raise ValueError("truth and predicted must have the same length")
    cells = Counter(zip(truth, predicted))
    return cells, Counter(truth), Counter(predicted)


def pairwise_scores(truth: Sequence[Hashable], predicted: Sequence[Hashable]) -> dict:
    """
    Pairwise precision, recall and F1: of the pairs of entries the method put in
    one cluster, how many belong to one true template, and of the pairs that
    belong together, how many it kept together.
    """
    cells, true_sizes, predicted_sizes = contingency(truth, predicted)
    together = sum(_pairs(n) for n in cells.values())
    predicted_pairs = sum(_pairs(n) for n in predicted_sizes.values())
    true_pairs = sum(_pairs(n) for n in true_sizes.values())
    precision = together / predicted_pairs if predicted_pairs else 1.0
    recall = together / true_pairs if true_pairs else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1, "entries": len(truth),
            "true_templates": len(true_sizes), "predicted_clusters": len(predicted_sizes)}


def merge_and_split_report(truth: Sequence[Hashable], predicted: Sequence[Hashable], examples: int = 5) -> dict:
    """
    Incorrect merges: predicted clusters that contain more than one true
    template ("impure"); entries outside the cluster's majority template are the
    ones wrongly merged. Incorrect splits: true templates spread over more than
    one predicted cluster; fragments beyond the largest are the wrongly split.
    """
    cells, _, predicted_sizes = contingency(truth, predicted)
    by_cluster: dict = defaultdict(list)
    by_template: dict = defaultdict(list)
    for (template, cluster), n in cells.items():
        by_cluster[cluster].append((n, template))
        by_template[template].append((n, cluster))

    merged = [(cluster, sorted(parts, reverse=True)) for cluster, parts in by_cluster.items() if len(parts) > 1]
    split = [(template, sorted(parts, reverse=True)) for template, parts in by_template.items() if len(parts) > 1]
    return {
        "merged_clusters": len(merged),
        "entries_wrongly_merged": sum(sum(n for n, _ in parts[1:]) for _, parts in merged),
        "split_templates": len(split),
        "extra_fragments": sum(len(parts) - 1 for _, parts in split),
        "entries_in_minor_fragments": sum(sum(n for n, _ in parts[1:]) for _, parts in split),
        "merged_examples": [{"cluster": str(c), "templates": [(str(t), n) for n, t in parts[:4]]}
                            for c, parts in sorted(merged, key=lambda item: -sum(n for n, _ in item[1]))[:examples]],
        "split_examples": [{"template": str(t), "clusters": [(str(c), n) for n, c in parts[:4]]}
                           for t, parts in sorted(split, key=lambda item: -sum(n for n, _ in item[1]))[:examples]],
    }


def precision_at_k(relevant_flags: Sequence[bool], k: int) -> float:
    """Share of the first k items that are relevant. Fewer than k items count as misses."""
    if k <= 0:
        raise ValueError("k must be positive")
    return sum(1 for flag in relevant_flags[:k] if flag) / k


def recall_at_k(covered_by_item: Sequence[Iterable[Hashable]], relevant: Iterable[Hashable], k: int) -> Optional[float]:
    """
    Share of the distinct relevant templates that appear among the first k items.
    `covered_by_item[i]` is the set of relevant templates item i stands for.
    None when nothing is relevant (those incidents are scored separately).
    """
    wanted = set(relevant)
    if not wanted:
        return None
    found: set = set()
    for item in covered_by_item[:k]:
        found.update(set(item) & wanted)
    return len(found) / len(wanted)


def reciprocal_rank(relevant_flags: Sequence[bool]) -> float:
    for position, flag in enumerate(relevant_flags, 1):
        if flag:
            return 1.0 / position
    return 0.0


def mean(values: Iterable[Optional[float]]) -> Optional[float]:
    kept = [v for v in values if v is not None]
    return sum(kept) / len(kept) if kept else None


def percentile(values: Sequence[float], fraction: float) -> float:
    if not values:
        return math.nan
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(fraction * len(ordered)) - 1))]
