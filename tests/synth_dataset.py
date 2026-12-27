"""Helpers for tests that load a generated dataset through the real application."""
import gzip
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import synth_logs  # noqa: E402


def generate(tmp_path_factory, profile="small", split="dev", seed=1):
    out = tmp_path_factory.mktemp(f"{profile}-{split}-{seed}")
    manifest = synth_logs.generate(profile, split, seed, str(out))
    return str(out / manifest["name"]), manifest


def read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def read_labels(root):
    with gzip.open(os.path.join(root, "truth", "labels.jsonl.gz"), "rt", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def upload_dataset(client, headers, root, manifest):
    """Upload every input file as its own log; returns {file name: response json}."""
    uploaded = {}
    for entry in manifest["files"]:
        with open(os.path.join(root, "inputs", entry["path"]), "rb") as handle:
            body = handle.read()
        response = client.post(
            "/admin/upload",
            headers=headers,
            data={"title": entry["path"], "service": entry["service"]},
            files={"file": (entry["path"], body, "application/octet-stream")},
        )
        assert response.status_code == 201, (entry["path"], response.text)
        uploaded[entry["path"]] = response.json()
    return uploaded
