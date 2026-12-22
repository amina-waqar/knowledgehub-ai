"""Who can make the health endpoints run the model."""
import httpx
import pytest

import llm
from config import settings
from conftest import login
from test_rag import FAILURES, SECRET, use_provider


@pytest.fixture(autouse=True)
def no_cached_result(monkeypatch):
    monkeypatch.setattr(llm, "_availability", None)


def fake_ollama(monkeypatch, models=("llama3.2:3b",)):
    """Records every request made to the provider."""
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        if request.url.path.endswith("/api/tags"):
            return httpx.Response(200, json={"models": [{"name": name} for name in models]})
        return httpx.Response(200, json={"message": {"content": "ok"}})

    use_provider(monkeypatch, "ollama", handler)
    monkeypatch.setattr(settings, "LLM_MODEL", "")
    return seen


def test_anonymous_checks_run_no_model_and_are_cached(client, monkeypatch):
    seen = fake_ollama(monkeypatch)

    bodies = [client.get("/health/llm").json() for _ in range(20)]

    assert seen == [("GET", "/v1/api/tags")]
    assert bodies[0] == bodies[-1] == {
        "provider": "ollama", "model": "llama3.2:3b", "reachable": True, "error": None, "check": "availability",
    }


def test_the_cache_expires(client, monkeypatch):
    seen = fake_ollama(monkeypatch)
    monkeypatch.setattr(settings, "LLM_HEALTH_CACHE_SECONDS", 0)

    client.get("/health/llm")
    client.get("/health/llm")

    assert len(seen) == 2


def test_a_missing_model_is_reported(client, monkeypatch):
    fake_ollama(monkeypatch, models=("other:1b",))

    body = client.get("/health/llm").json()

    assert (body["reachable"], body["error"]) == (False, "model_not_found")


def test_failures_report_only_a_category(client, monkeypatch, caplog):
    use_provider(monkeypatch, "ollama", FAILURES["http_500"])

    response = client.get("/health/llm")

    assert response.json()["error"] == "http_500"
    assert SECRET not in response.text + caplog.text.replace("HTTP Request:", "")


def test_only_a_global_admin_can_run_the_model(client, make_user, monkeypatch):
    seen = fake_ollama(monkeypatch)
    make_user("alice")
    make_user("root", is_admin=True)

    assert client.post("/health/llm/inference").status_code == 401
    assert client.post("/health/llm/inference", headers=login(client, "alice")).status_code == 403
    assert seen == []

    body = client.post("/health/llm/inference", headers=login(client, "root")).json()

    assert seen == [("POST", "/v1/api/chat")]
    assert (body["reachable"], body["check"]) == (True, "inference")


def test_the_liveness_probe_does_not_touch_the_provider(client, monkeypatch):
    seen = fake_ollama(monkeypatch)

    assert client.get("/health").status_code == 200
    assert seen == []
