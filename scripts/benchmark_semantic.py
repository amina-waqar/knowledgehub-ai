"""
What semantic retrieval costs: latency (cold and warm cache), memory and cache storage.

    python scripts/benchmark_semantic.py datasets/medium-dev-s1 docs/benchmarks/m2-semantic-cost.json

Loads one synthetic dataset into a throwaway database, then times investigate() for the same incidents with
semantic retrieval off, on with an empty cache (cold), and on with a filled cache (warm). Memory is the
process's working set, read from the operating system, before and after the model is loaded.
"""
import ctypes
import json
import os
import shutil
import statistics
import sys
import time
from ctypes import wintypes

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from evaluation import harness  # noqa: E402
from evaluation.eval_retrieval import NOTICE_DELAY, load_truth, parse_time  # noqa: E402

import investigation  # noqa: E402
import main  # noqa: E402
import models  # noqa: E402
import semantic  # noqa: E402
from config import settings  # noqa: E402


class Counters(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t)]


def working_set_mb():
    counters = Counters()
    counters.cb = ctypes.sizeof(Counters)
    kernel, psapi = ctypes.WinDLL("kernel32"), ctypes.WinDLL("psapi")
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
    return round(counters.WorkingSetSize / 1e6)


def run(dataset, out):
    incidents, _ = load_truth(dataset)
    with open(os.path.join(dataset, "inputs", "manifest.json"), encoding="utf-8") as handle:
        manifest = json.load(handle)
    directory = harness.temporary_directory()
    loaded = harness.Loaded(directory)
    try:
        began_upload = time.perf_counter()
        loaded.upload(dataset, manifest)
        upload_s = time.perf_counter() - began_upload
        cases = []
        for truth in incidents:
            description = truth["alternatives"]["nontechnical"][0] if truth["alternatives"].get("nontechnical") else truth["description"]
            started = (parse_time(truth["window"]["start"]) + NOTICE_DELAY).isoformat().replace("+00:00", "Z")
            cases.append(loaded.create_incident(description[:100], description, started))

        def timed(label):
            times = []
            with loaded.sessions() as db:
                for incident_id in cases:
                    incident = db.get(models.Incident, incident_id)
                    began = time.perf_counter()
                    investigation.investigate(db, incident, "", 5)
                    times.append((time.perf_counter() - began) * 1000)
            return {"label": label, "n": len(times), "median_ms": round(statistics.median(times)), "mean_ms": round(statistics.mean(times)),
                    "max_ms": round(max(times)), "first_ms": round(times[0])}

        with loaded.sessions() as db:
            entries = db.query(models.LogEntry).count()
        result = {"dataset": os.path.basename(dataset), "entries": entries, "incidents": len(cases), "ingestion_s": round(upload_s, 1), "ingestion_entries_per_s": round(entries / upload_s), "working_set_mb": {"after_ingestion": working_set_mb()}}
        settings.SEMANTIC_RETRIEVAL = False
        result["off"] = timed("semantic off")
        began = time.perf_counter()
        semantic._model()
        result["model_load_s"] = round(time.perf_counter() - began, 1)
        result["working_set_mb"]["after_model_load"] = working_set_mb()
        settings.SEMANTIC_RETRIEVAL = True
        semantic.clear_cache()
        result["cold"] = timed("semantic on, empty cache (first pass; later incidents reuse what earlier ones embedded)")
        result["cache_entries"] = len(semantic._cache)
        result["cache_mb_float32"] = round(len(semantic._cache) * 384 * 4 / 1e6, 2)
        result["warm"] = timed("semantic on, filled cache")
        result["working_set_mb"]["after_semantic"] = working_set_mb()
    finally:
        loaded.close()
        shutil.rmtree(directory, ignore_errors=True)
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=1)
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    run(os.path.abspath(sys.argv[1]), sys.argv[2])
