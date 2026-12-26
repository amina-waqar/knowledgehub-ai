"""Semantic scoring: a second text signal that can fail safely."""

import numpy as np

import semantic
from conftest import create_incident
from test_investigation import evidence, line, put


class FakeModel:
    """Maps words to axes so that 'purchase' and 'payment' are close and 'cleanup' is not."""
    AXES = {"purchase": 0, "buy": 0, "payment": 0, "card": 0, "cleanup": 1, "archive": 1}

    def encode(self, texts, **_):
        out = []
        for text in texts:
            vector = np.zeros(4)
            for word in text.lower().split():
                if word.strip(".,:") in self.AXES:
                    vector[self.AXES[word.strip(".,:")]] += 1
            vector[3] = 0.01
            out.append(vector / np.linalg.norm(vector))
        return np.array(out)


def test_scores_are_cached_and_cosine_like(monkeypatch):
    monkeypatch.setattr(semantic, "_model", lambda: FakeModel())
    semantic.clear_cache()

    first = semantic.scores(1, "purchase", [("a", "payment failed"), ("b", "archive cleanup")])
    again = semantic.scores(1, "purchase", [("a", "payment failed")])

    assert first["a"] > 0.9 and first["b"] < 0.1
    assert again["a"] == first["a"]
    assert len(semantic._cache) == 2


def test_the_cache_is_per_workspace(monkeypatch):
    monkeypatch.setattr(semantic, "_model", lambda: FakeModel())
    semantic.clear_cache()

    semantic.scores(1, "purchase", [("a", "payment failed")])
    semantic.scores(2, "purchase", [("a", "payment failed")])

    assert len(semantic._cache) == 2


def test_an_unavailable_model_gives_none_not_an_error(monkeypatch):
    def broken():
        raise RuntimeError("no model")
    monkeypatch.setattr(semantic, "_model", broken)

    assert semantic.scores(1, "purchase", [("a", "payment failed")]) is None


def test_meaning_finds_a_failure_that_shares_no_word_with_the_report(client, admin_headers, monkeypatch):
    monkeypatch.setattr(semantic, "_model", lambda: FakeModel())
    monkeypatch.setattr(semantic.settings, "SEMANTIC_RETRIEVAL", True)
    semantic.clear_cache()
    put(client, admin_headers, [line(m, "ERROR", f"Card payment {m} declined by provider") for m in range(30, 40)]
        + [line(m, "ERROR", f"Archive cleanup {m} crashed") for m in range(30, 40)])
    incident = create_incident(client, admin_headers, title="Cannot buy", description="I tried to buy something", started_at="2024-06-01T10:30:00Z")

    items = evidence(client, admin_headers, incident["id"])["log_evidence"]

    assert items and "payment" in items[0]["message"]
    assert not any("cleanup" in item["message"] for item in items)
