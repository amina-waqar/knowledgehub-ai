"""The metrics, checked on cases small enough to count by hand."""
import math
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from evaluation import metrics  # noqa: E402


def test_perfect_clustering_scores_one():
    truth = ["a", "a", "b", "b", "b"]
    result = metrics.pairwise_scores(truth, ["x", "x", "y", "y", "y"])
    assert (result["precision"], result["recall"], result["f1"]) == (1.0, 1.0, 1.0)


def test_pairwise_counts_by_hand():
    # truth pairs: aa(1) + bbb(3) = 4. predicted: xxy... {x:3 (a,a,b), y:2 (b,b)} = 3 + 1 = 4.
    # pairs both together: (a,a) in x = 1; (b,b) in y = 1 -> 2.
    result = metrics.pairwise_scores(["a", "a", "b", "b", "b"], ["x", "x", "x", "y", "y"])
    assert result["precision"] == pytest.approx(2 / 4)
    assert result["recall"] == pytest.approx(2 / 4)
    assert result["f1"] == pytest.approx(0.5)


def test_everything_in_one_cluster_has_full_recall_and_low_precision():
    truth = ["a", "a", "b", "b"]
    result = metrics.pairwise_scores(truth, ["z"] * 4)
    assert result["recall"] == 1.0
    assert result["precision"] == pytest.approx(2 / 6)


def test_every_entry_alone_has_full_precision_and_no_recall():
    result = metrics.pairwise_scores(["a", "a", "b", "b"], ["1", "2", "3", "4"])
    assert result["precision"] == 1.0 and result["recall"] == 0.0 and result["f1"] == 0.0


def test_scores_work_at_a_million_entries_without_enumerating_pairs():
    truth = [i % 50 for i in range(1_000_000)]
    result = metrics.pairwise_scores(truth, truth)
    assert result["f1"] == 1.0


def test_merges_and_splits_are_counted_separately():
    truth = ["a", "a", "a", "b", "b", "c"]
    predicted = ["1", "1", "2", "3", "3", "3"]
    report = metrics.merge_and_split_report(truth, predicted)
    # cluster 3 holds b,b,c: one incorrect merge, one entry wrongly merged.
    assert report["merged_clusters"] == 1 and report["entries_wrongly_merged"] == 1
    # template a is in clusters 1 and 2: one extra fragment.
    assert report["split_templates"] == 1 and report["extra_fragments"] == 1
    assert report["merged_examples"][0]["cluster"] == "3"


def test_a_clean_clustering_reports_no_merges_or_splits():
    report = metrics.merge_and_split_report(["a", "b", "b"], ["x", "y", "y"])
    assert report["merged_clusters"] == 0 and report["split_templates"] == 0


def test_precision_at_k_counts_missing_items_as_misses():
    assert metrics.precision_at_k([True, False, True], 3) == pytest.approx(2 / 3)
    assert metrics.precision_at_k([True, True], 5) == pytest.approx(2 / 5)
    with pytest.raises(ValueError):
        metrics.precision_at_k([True], 0)


def test_recall_counts_distinct_templates_so_repeats_do_not_inflate_it():
    covered = [{"a"}, {"a"}, {"a"}, {"b"}]
    assert metrics.recall_at_k(covered, {"a", "b", "c"}, 3) == pytest.approx(1 / 3)
    assert metrics.recall_at_k(covered, {"a", "b", "c"}, 4) == pytest.approx(2 / 3)
    assert metrics.recall_at_k(covered, set(), 4) is None


def test_reciprocal_rank_and_mean_ignore_missing_values():
    assert metrics.reciprocal_rank([False, False, True]) == pytest.approx(1 / 3)
    assert metrics.reciprocal_rank([False]) == 0.0
    assert metrics.mean([1.0, None, 3.0]) == 2.0
    assert metrics.mean([None]) is None


def test_percentile_uses_nearest_rank():
    values = list(range(1, 101))
    assert metrics.percentile(values, 0.5) == 50
    assert metrics.percentile(values, 0.95) == 95
    assert math.isnan(metrics.percentile([], 0.5))
