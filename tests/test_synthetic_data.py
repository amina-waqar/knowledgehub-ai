"""
The synthetic dataset generator: reproducibility, label integrity, and the
separation between what the application is given and what only the evaluation
may read.
"""
import gzip
import hashlib
import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import synth_logs  # noqa: E402
import synth_scenarios  # noqa: E402

from config import settings  # noqa: E402

# Changes only when the generator or its scenario data change on purpose; bump
# synth_logs.GENERATOR_VERSION in the same commit.
SMALL_DEV_MANIFEST_SHA256 = "4bdbb5004b00e657514451e464a3a45c70376b6e8bb05e665b22d010ec0586f5"


def read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def read_labels(root):
    with gzip.open(os.path.join(root, "truth", "labels.jsonl.gz"), "rt", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def tree_hashes(root):
    out = {}
    for folder, _, names in os.walk(root):
        for name in names:
            path = os.path.join(folder, name)
            with open(path, "rb") as handle:
                out[os.path.relpath(path, root)] = hashlib.sha256(handle.read()).hexdigest()
    return out


@pytest.fixture(scope="module")
def small(tmp_path_factory):
    out = tmp_path_factory.mktemp("small")
    manifest = synth_logs.generate("small", "dev", 1, str(out))
    return str(out / manifest["name"]), manifest


@pytest.fixture(scope="module")
def heldout(tmp_path_factory):
    out = tmp_path_factory.mktemp("heldout")
    manifest = synth_logs.generate("medium", "heldout", 5, str(out))
    return str(out / manifest["name"]), manifest


def test_same_profile_split_and_seed_give_identical_bytes(small, tmp_path):
    root, _ = small
    again = synth_logs.generate("small", "dev", 1, str(tmp_path))
    assert tree_hashes(root) == tree_hashes(str(tmp_path / again["name"]))


def test_a_different_seed_gives_different_data(small, tmp_path):
    _, first = small
    other = synth_logs.generate("small", "dev", 2, str(tmp_path))
    assert [f["sha256"] for f in first["files"]] != [f["sha256"] for f in other["files"]]


@pytest.mark.skipif(SMALL_DEV_MANIFEST_SHA256 is None, reason="pinned after the first accepted generation")
def test_the_small_dev_dataset_matches_its_pinned_hash(small):
    root, _ = small
    with open(os.path.join(root, "inputs", "manifest.json"), "rb") as handle:
        assert hashlib.sha256(handle.read()).hexdigest() == SMALL_DEV_MANIFEST_SHA256


def test_manifest_hashes_and_counts_match_the_files(small):
    root, manifest = small
    lines = 0
    for entry in manifest["files"]:
        with open(os.path.join(root, "inputs", entry["path"]), "rb") as handle:
            body = handle.read()
        assert hashlib.sha256(body).hexdigest() == entry["sha256"]
        assert len(body) == entry["bytes"]
        assert body.count(b"\n") == entry["lines"]
        lines += entry["lines"]
    assert manifest["totals"]["lines"] == lines
    assert manifest["totals"]["logical_events"] == synth_logs.PROFILES["small"]
    assert manifest["generator_version"] == synth_logs.GENERATOR_VERSION


def test_inputs_hold_nothing_the_evaluation_alone_may_read(small):
    root, manifest = small
    assert sorted(os.listdir(os.path.join(root, "inputs"))) == sorted([f["path"] for f in manifest["files"]] + ["manifest.json"])
    vocabulary = set(synth_scenarios.TEMPLATES) | set(synth_scenarios.ACCESS) | set(synth_scenarios.SCENARIOS)
    vocabulary |= {"distractor", "symptom", "instance", "expected_uncertainty", "relevant_template"}
    for name in os.listdir(os.path.join(root, "inputs")):
        with open(os.path.join(root, "inputs", name), encoding="utf-8") as handle:
            text = handle.read()
        leaked = sorted(word for word in vocabulary if re.search(rf"\b{re.escape(word)}\b", text))
        assert leaked == [], f"{name} mentions {leaked}"


def test_every_label_points_at_the_line_it_describes(small):
    root, manifest = small
    cache = {}
    for entry in manifest["files"]:
        with open(os.path.join(root, "inputs", entry["path"]), encoding="utf-8") as handle:
            cache[entry["path"]] = handle.read().split("\n")
    labels = read_labels(root)
    assert len(labels) == synth_logs.PROFILES["small"]
    for label in labels:
        line = cache[label["file"]][label["line"] - 1]
        if label["format"] == "access":
            stamp = label["ts"][:19].replace("T", " ")
            assert "HTTP/1.1" in line
            assert label["ts"][8:10] in line
        else:
            assert label["ts"][:10] in line.replace(",", ".") or label["ts"][:10] in line.replace(" ", "T")


def test_truth_is_consistent_with_the_labels(small):
    root, _ = small
    labels = read_labels(root)
    incidents = read_json(os.path.join(root, "truth", "incidents.json"))
    assert len(incidents) == synth_logs.INCIDENTS["small"]
    for incident in incidents:
        mine = [l for l in labels if l["instance"] == incident["id"]]
        evidence = [l for l in mine if l["label"] in ("cause", "symptom")]
        assert sorted({l["tid"] for l in evidence}) == incident["relevant_template_ids"]
        assert len(evidence) == incident["relevant_event_count"]
        assert {l["tid"] for l in mine if l["label"] == "distractor"} == set(incident["distractor_template_ids"])
        for label in mine:
            assert incident["window"]["start"] <= label["ts"][:19] + "Z" <= incident["window"]["end"], "events stay in their window"
        if incident["scenario"] == "healthy":
            assert evidence == [] and incident["expected_uncertainty"] == "insufficient"
        assert incident["description"] and incident["title"]
    scenarios = {i["scenario"] for i in incidents}
    assert {"healthy", "ambiguous", "upstream_partial"} <= scenarios


def test_noise_events_use_incident_templates_outside_the_windows(small):
    root, _ = small
    labels = read_labels(root)
    incidents = read_json(os.path.join(root, "truth", "incidents.json"))
    noise = [l for l in labels if l["label"] == "noise"]
    assert noise, "hard negatives exist"
    for label in noise:
        for incident in incidents:
            if label["tid"] in incident["relevant_template_ids"]:
                stamp = label["ts"][:19] + "Z"
                assert not (incident["window"]["start"] <= stamp <= incident["window"]["end"])


def test_security_examples_are_recorded_and_present_only_as_invented_text(small):
    root, manifest = small
    truth = read_json(os.path.join(root, "truth", "security.json"))
    kinds = {e["kind"] for e in truth["examples"]}
    assert {"injection"} <= kinds and len(truth["examples"]) >= 3
    for example in truth["examples"]:
        with open(os.path.join(root, "inputs", example["file"]), encoding="utf-8") as handle:
            line = handle.read().split("\n")[example["line"] - 1]
        if example["secret"]:
            assert example["secret"] in line
            assert "SYNTHETIC" in example["secret"]
        if example["text"]:
            assert example["text"] in line


def test_the_two_splits_share_no_scenario_wording_or_service_names(heldout):
    dev_names = set(synth_scenarios.SERVICE_NAMES["dev"].values())
    held_names = set(synth_scenarios.SERVICE_NAMES["heldout"].values())
    assert dev_names.isdisjoint(held_names)
    dev_text = {t for styles in synth_scenarios.DESCRIPTIONS["dev"].values() for items in styles.values() for t in items}
    held_text = {t for styles in synth_scenarios.DESCRIPTIONS["heldout"].values() for items in styles.values() for t in items}
    assert dev_text.isdisjoint(held_text)
    for tid, (_, _, variants) in synth_scenarios.TEMPLATES.items():
        assert not ({"A", "B"} & variants.keys()) or "C" in variants or tid.startswith("tls")

    root, _ = heldout
    labels = read_labels(root)
    scenario_variants = {l["variant"] for l in labels if l["label"] in ("cause", "symptom", "distractor", "noise")}
    assert scenario_variants == {"C"}
    incidents = read_json(os.path.join(root, "truth", "incidents.json"))
    assert "cert_expiry" in {i["scenario"] for i in incidents}
    assert "cert_expiry" not in synth_scenarios.SPLIT_SCENARIOS["dev"]
    assert {l["service"] for l in labels} <= held_names


def test_files_are_cut_to_stay_inside_the_upload_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(synth_logs, "MAX_FILE_LINES", 60)
    manifest = synth_logs.generate("small", "dev", 3, str(tmp_path))
    assert len(manifest["files"]) > 8
    for entry in manifest["files"]:
        assert entry["lines"] <= 60 + 8
    labels = read_labels(str(tmp_path / manifest["name"]))
    assert len(labels) == synth_logs.PROFILES["small"]
    assert max(l["line"] for l in labels) <= 60 + 8


def test_real_file_sizes_are_below_the_application_limits(heldout):
    _, manifest = heldout
    assert synth_logs.MAX_FILE_LINES <= settings.MAX_LOG_LINES
    assert synth_logs.MAX_FILE_BYTES <= settings.MAX_LOG_UPLOAD_MB * 1024 * 1024
    for entry in manifest["files"]:
        assert entry["lines"] <= settings.MAX_LOG_LINES
        assert entry["bytes"] <= settings.MAX_LOG_UPLOAD_MB * 1024 * 1024
