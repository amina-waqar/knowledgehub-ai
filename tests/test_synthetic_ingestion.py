"""
Ingestion checked against generated datasets: every formatted record, every
malformed one, redaction, duplicates, limits, isolation and exploration. The
expected values come from the generator's labels, which the application never sees.
"""
import collections
import json

import pytest

import models
from config import settings
from conftest import login
from logs import as_utc
from synth_dataset import generate, read_json, read_labels, upload_dataset


@pytest.fixture(scope="module")
def dataset(tmp_path_factory):
    return generate(tmp_path_factory, "small", "dev", 1)


@pytest.fixture
def loaded(client, db, admin_headers, dataset):
    root, manifest = dataset
    return upload_dataset(client, admin_headers, root, manifest)


def by_line(db, document_id):
    rows = db.query(models.LogEntry).filter(models.LogEntry.document_id == document_id).all()
    return {row.line_number: row for row in rows}


def test_every_format_is_ingested_with_the_labelled_level_service_and_time(client, db, dataset, loaded):
    root, manifest = dataset
    labels = read_labels(root)
    mismatches = []
    for label in labels:
        document = loaded[label["file"]]
        entry = by_line(db, document["id"]).get(label["line"])
        if entry is None:
            mismatches.append((label["file"], label["line"], "missing"))
            continue
        if entry.level != label["level"]:
            mismatches.append((label["file"], label["line"], "level", entry.level, label["level"]))
        if entry.service != label["service"]:
            mismatches.append((label["file"], label["line"], "service", entry.service, label["service"]))
        # An access line has whole seconds only.
        precision = 19 if label["format"] == "access" else 23
        if as_utc(entry.timestamp).strftime("%Y-%m-%dT%H:%M:%S.%f")[:precision] != label["ts"][:precision]:
            mismatches.append((label["file"], label["line"], "timestamp", entry.timestamp, label["ts"]))
        if label["lines"] > 1 and "\n" not in entry.message:
            mismatches.append((label["file"], label["line"], "multiline lost"))
    assert mismatches == []


def test_counts_match_labels_and_malformed_records_are_handled(client, db, dataset, loaded):
    root, manifest = dataset
    labels = read_labels(root)
    malformed = read_json(root + "/truth/security.json")["malformed"]
    for name, document in loaded.items():
        expected_labelled = sum(1 for l in labels if l["file"] == name)
        bad = [m for m in malformed if m["file"] == name]
        stored = db.query(models.LogEntry).filter(models.LogEntry.document_id == document["id"]).count()
        # A blank line is skipped; every other malformed line becomes its own record.
        assert stored == expected_labelled + sum(1 for m in bad if m["kind"] != "blank"), name
        assert document["ingest_stats"]["blank_lines"] == sum(1 for m in bad if m["kind"] == "blank")
        for item in bad:
            if item["kind"] == "truncated_json":
                entry = by_line(db, document["id"])[item["line"]]
                assert entry.parse_status == "unparsed"
                assert entry.level == "UNKNOWN"


def test_synthetic_secrets_do_not_survive_ingestion(client, db, dataset, loaded):
    root, _ = dataset
    secrets = [e["secret"] for e in read_json(root + "/truth/security.json")["examples"] if e["secret"]]
    assert secrets, "the dataset contains secrets to look for"
    for entry in db.query(models.LogEntry).all():
        stored = f"{entry.message}\n{entry.raw}\n{json.dumps(entry.attributes)}"
        for secret in secrets:
            assert secret not in stored, (entry.id, secret)


def test_the_whole_dataset_is_one_workspace_and_others_see_nothing(client, db, make_user, loaded):
    make_user("mallory")
    outsider = login(client, "mallory")
    assert client.get("/documents", headers=outsider).json()["documents"] == []
    for document in loaded.values():
        assert client.get(f"/logs/{document['id']}/summary", headers=outsider).status_code == 404
        assert client.get(f"/logs/{document['id']}/entries", headers=outsider).status_code == 404
    workspaces = {row.workspace_id for row in db.query(models.LogEntry).all()}
    assert len(workspaces) == 1


def test_uploading_the_same_files_again_is_refused_and_stores_nothing(client, db, admin_headers, dataset, loaded):
    root, manifest = dataset
    before = db.query(models.LogEntry).count()
    for entry in manifest["files"]:
        with open(f"{root}/inputs/{entry['path']}", "rb") as handle:
            response = client.post("/admin/upload", headers=admin_headers, data={"title": "again"},
                                   files={"file": (entry["path"], handle.read(), "text/plain")})
        assert response.status_code == 409
    db.expire_all()
    assert db.query(models.LogEntry).count() == before


def test_a_refused_upload_leaves_no_partial_data_and_the_next_upload_works(client, db, admin_headers, dataset, monkeypatch):
    root, manifest = dataset
    largest = max(manifest["files"], key=lambda f: f["lines"])
    monkeypatch.setattr(settings, "MAX_LOG_LINES", largest["lines"] - 1)
    with open(f"{root}/inputs/{largest['path']}", "rb") as handle:
        body = handle.read()
    refused = client.post("/admin/upload", headers=admin_headers, data={"title": "too long"},
                          files={"file": (largest["path"], body, "text/plain")})
    assert refused.status_code == 413
    assert db.query(models.LogEntry).count() == 0 and db.query(models.Document).count() == 0

    monkeypatch.setattr(settings, "MAX_LOG_LINES", largest["lines"])
    accepted = client.post("/admin/upload", headers=admin_headers, data={"title": "fits"},
                           files={"file": (largest["path"], body, "text/plain")})
    assert accepted.status_code == 201


def test_filters_agree_with_the_labels(client, dataset, loaded, admin_headers):
    root, manifest = dataset
    labels = read_labels(root)
    incidents = read_json(root + "/truth/incidents.json")

    def total(document, **params):
        response = client.get(f"/logs/{document['id']}/entries", params={"include_total": "true", "limit": 1, **params}, headers=admin_headers)
        assert response.status_code == 200, response.text
        return response.json()["total"]

    for name, document in loaded.items():
        mine = [l for l in labels if l["file"] == name]
        for level in ("ERROR", "WARN", "INFO"):
            assert total(document, level=level) == sum(1 for l in mine if l["level"] == level), (name, level)
        assert total(document, service=mine[0]["service"]) == len(mine)

        window = incidents[0]["window"]
        inside = sum(1 for l in mine if window["start"].replace("Z", ".000Z") <= l["ts"] <= window["end"].replace("Z", ".000Z"))
        assert total(document, start=window["start"], end=window["end"]) == inside, name

    orders = loaded['orders-service.log']
    with open(f"{root}/inputs/orders-service.log", encoding="utf-8") as handle:
        wanted = sum(1 for line in handle if line[:2] == "20" and "pool" in line.lower())
    assert wanted > 0
    assert total(orders, q="pool") == wanted
