"""The 'Recurring problems' list: failures that repeat, not routine activity or one-off events."""

from conftest import upload
from test_investigation import line, put


def _clusters(client, headers, document_id, **query):
    response = client.get(f"/logs/{document_id}/clusters", headers=headers, params=query)
    assert response.status_code == 200, response.text
    return response.json()


def _document(client, headers, lines, service=None):
    body = put(client, headers, lines, service=service)
    return body.get("document_id") or body.get("id") or body["document"]["id"]


def test_successful_requests_and_single_events_are_not_recurring_problems(client, admin_headers):
    lines = (
        [f"2024-06-01T10:{m:02d}:00Z INFO GET /api/orders/{1000 + m} 200" for m in range(40)]
        + [line(m, "ERROR", f"Connection pool exhausted: {90 + m} of 100 in use") for m in range(5)]
        + [line(50, "ERROR", "Card declined for one customer")]
    )
    document_id = _document(client, admin_headers, lines)

    body = _clusters(client, admin_headers, document_id)

    messages = [c["example_message"] for c in body["clusters"]]
    assert len(body["clusters"]) == 1 and "pool exhausted" in messages[0]
    assert all(c["recurring"] and c["condition"] in ("failure", "degradation") for c in body["clusters"])
    assert body["omitted"] == 2


def test_failures_are_listed_before_more_frequent_routine_activity(client, admin_headers):
    lines = (
        [f"2024-06-01T10:{m:02d}:00Z WARN Retrying request {m}" for m in range(30)]
        + [line(m, "ERROR", f"Payment provider timeout after {3000 + m} ms") for m in range(4)]
    )
    document_id = _document(client, admin_headers, lines)

    clusters = _clusters(client, admin_headers, document_id, scope="all")["clusters"]

    assert clusters[0]["condition"] == "failure"
    assert clusters[0]["count"] < clusters[1]["count"]


def test_the_pattern_hides_variable_identifiers(client, admin_headers):
    lines = [line(m, "ERROR", f"Login failed for user_id={7000 + m} trace=ab12cd34ef56{m:02d}") for m in range(6)]
    document_id = _document(client, admin_headers, lines)

    cluster = _clusters(client, admin_headers, document_id)["clusters"][0]

    assert "7000" not in cluster["pattern"] and "<ID>" in cluster["pattern"]


def test_access_lines_get_an_inferred_label_and_explicit_services_are_marked_recorded(client, admin_headers):
    access = [f"2024-06-01T10:{m:02d}:00Z ERROR GET /api/orders/{m} 500" for m in range(5)]
    document_id = _document(client, admin_headers, access)
    labelled = _document(client, admin_headers, [line(m, "ERROR", f"Disk full on node {m}") for m in range(5)], service="storage")

    inferred = _clusters(client, admin_headers, document_id)["clusters"][0]
    recorded = _clusters(client, admin_headers, labelled)["clusters"][0]

    assert (inferred["service_source"], recorded["service_source"]) == ("inferred", "recorded")
    assert recorded["service"] == "storage"


def test_routine_cleanup_that_mentions_expired_things_is_not_a_recurring_failure(client, admin_headers):
    """Found in the Milestone 2 acceptance run: 'removed 214 expired sessions' (INFO) was listed as a Failure."""
    lines = (
        [line(m, "INFO", f"removed {200 + m} expired sessions in 1.{m}s") for m in range(6)]
        + [line(m, "ERROR", f"Connection pool exhausted: {90 + m} of 100 in use") for m in range(5)]
    )
    document_id = _document(client, admin_headers, lines)

    body = _clusters(client, admin_headers, document_id)

    assert [c["condition"] for c in body["clusters"]] == ["failure"]
    assert "expired sessions" not in body["clusters"][0]["example_message"]
    everything = _clusters(client, admin_headers, document_id, scope="all")["clusters"]
    cleanup = [c for c in everything if "expired sessions" in c["example_message"]]
    assert cleanup and cleanup[0]["condition"] == "normal"


def test_an_expired_credential_error_is_still_a_failure(client, admin_headers):
    lines = [line(m, "ERROR", f"token expired for session {m}") for m in range(4)] + [line(m, "INFO", f"removed {m} expired sessions") for m in range(4)]
    document_id = _document(client, admin_headers, lines)

    conditions = {c["example_message"].split()[0]: c["condition"] for c in _clusters(client, admin_headers, document_id, scope="all")["clusters"]}

    assert conditions["token"] == "failure"
