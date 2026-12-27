"""Citation validation, support checking and the deterministic fallback."""

import grounding
import llm
from test_investigation import evidence, line, put
from conftest import ask, create_incident

LOGS = {"L1": "ERROR Connection pool exhausted: 95 of 100 in use", "L2": "ERROR Redis timeout after 3005 ms reading key"}


def test_valid_citation_to_a_matching_record_is_supported():
    report = grounding.check("The connection pool was exhausted, 95 of 100 in use [L1].", LOGS, {})

    assert report["invalid_citations"] == []
    assert report["supported_share"] == 1.0


def test_a_citation_to_a_record_that_was_not_provided_is_invalid():
    report = grounding.check("The database ran out of disk space [L9].", LOGS, {})

    assert report["invalid_citations"] == ["L9"]
    assert grounding.acceptable(report, needs_citations=True)[0] is False


def test_valid_syntax_does_not_mean_the_record_supports_the_sentence():
    # The reference exists, but the sentence is about something the record does not say.
    report = grounding.check("The payment provider rejected every card transaction [L1].", LOGS, {})

    assert report["invalid_citations"] == []
    assert report["weakly_supported_count"] == 1
    assert report["supported_share"] == 0.0


def test_an_uncited_statement_about_the_logs_is_counted():
    report = grounding.check("The cache logged 40 timeouts between 10:00 and 10:05.", LOGS, {})

    assert report["uncited_factual_count"] == 1


def test_hedged_advice_is_not_counted_as_an_uncited_claim():
    report = grounding.check("The database may be running out of connections, so check the pool limit.", LOGS, {})

    assert report["uncited_factual_count"] == 0


def test_invalid_references_are_removed_from_text_that_is_kept():
    assert "[L9]" not in grounding.strip_invalid("It failed [L9] and [L1].", ["L9"])
    assert "[L1]" in grounding.strip_invalid("It failed [L9] and [L1].", ["L9"])


def test_fallback_text_separates_observations_from_hypotheses():
    text = grounding.fallback_text(
        {"observations": ["[1] ERROR pool exhausted"], "explanations": [{"explanation": "The database may be out of connections.", "supported_by": [1]}],
         "conflicts": [], "next_steps": ["Compare open connections with the limit."]}, [])

    assert text.index("What the logs show") < text.index("Possible explanations") < text.index("What to check next")
    assert "hypotheses" in text and "[L1]" in text


def _stub(monkeypatch, text):
    async def fake(system, user, evidence=None):
        return llm.LLMResult(text=text, provider="stub", model="stub")
    monkeypatch.setattr(llm, "generate", fake)


def _incident(client, headers):
    put(client, headers, [line(m, "ERROR", f"Connection pool exhausted: {90 + m} of 100 in use") for m in range(8)])
    return create_incident(client, headers, title="Checkout is slow", description="connection pool exhausted",
                           started_at="2024-06-01T10:05:00Z")


def test_an_answer_with_made_up_references_is_replaced_by_the_rule_based_review(client, admin_headers, monkeypatch):
    incident = _incident(client, admin_headers)
    _stub(monkeypatch, "The disk filled up [L7]. The load balancer crashed [L8]. Restart everything [L9].")

    body = ask(client, admin_headers, incident["id"], "what is wrong").json()

    assert body["grounding"]["used"] == "deterministic_fallback"
    assert "disk filled" not in body["answer"]
    assert "What the logs show" in body["answer"]
    assert "L7" in body["grounding"]["invalid_citations"]
    # The reason is reported once, in grounding.fallback_reason, not also appended to the answer text.
    assert "was not used" not in body["answer"]
    assert body["grounding"]["fallback_reason"]


def test_a_well_cited_answer_is_kept_and_reported(client, admin_headers, monkeypatch):
    incident = _incident(client, admin_headers)
    _stub(monkeypatch, "Observed: the connection pool was exhausted, 90 of 100 in use [L1]. Possible explanation: the pool limit is too low.")

    body = ask(client, admin_headers, incident["id"], "what is wrong").json()

    assert body["grounding"]["used"] == "model"
    assert body["grounding"]["invalid_citations"] == []
    assert "pool was exhausted" in body["answer"]


def test_runbook_availability_is_reported_apart_from_log_strength(client, admin_headers):
    incident = _incident(client, admin_headers)

    status = ask(client, admin_headers, incident["id"], "what is wrong").json()["evidence_status"]

    assert status["runbooks"]["available"] is False
    assert status["logs"]["strength"] in ("strong", "partial")


def test_fallback_observations_use_the_same_reference_labels_as_the_explanations():
    """Found in the Milestone 2 acceptance run: bare [1] markers made the screen claim the answer cited unknown sources."""
    text = grounding.fallback_text({"observations": ["[1] ERROR pool exhausted", "[2] WARN slow", "No numbered record here"],
                                    "explanations": [], "conflicts": [], "next_steps": []}, [])
    assert "[L1] ERROR pool exhausted" in text and "[L2] WARN slow" in text
    assert "- [1]" not in text and "- [2]" not in text
