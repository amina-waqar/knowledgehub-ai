"""Personal data in log text: pseudonyms at the display and model boundary, and what the app logs."""

import logging

import llm
import pseudonyms
from conftest import ask, create_incident
from test_investigation import evidence, line, put

RAW = [
    "alice@example.com", "203.0.113.77", "2001:db8:85a3::8a2e:370:7334",
]


def test_the_same_value_gets_the_same_tag_in_one_workspace_and_a_different_tag_in_another():
    one = pseudonyms.tag("ip", "203.0.113.77", 1)

    assert one == pseudonyms.tag("ip", "203.0.113.77", 1)
    assert one != pseudonyms.tag("ip", "203.0.113.77", 2)
    assert one != pseudonyms.tag("ip", "203.0.113.78", 1)
    assert "203.0.113.77" not in one


def test_tags_depend_on_the_server_secret(monkeypatch):
    before = pseudonyms.tag("email", "a@example.com", 1)
    monkeypatch.setattr(pseudonyms.settings, "PSEUDONYM_KEY", "a-different-key")

    assert pseudonyms.tag("email", "a@example.com", 1) != before


def test_emails_addresses_and_usernames_are_masked_and_relationships_survive():
    text = "login failed for user=alice from 203.0.113.77 (alice@example.com); retry from 203.0.113.77, 2001:db8:85a3::8a2e:370:7334"

    masked = pseudonyms.mask(text, 7)

    for value in RAW:
        assert value not in masked
    assert "user=alice" not in masked
    assert masked.count(pseudonyms.tag("ip", "203.0.113.77", 7)) == 2     # the same client is still recognisably one client
    assert "user=<user:" in masked and "login failed" in masked


def test_masking_twice_changes_nothing_more():
    once = pseudonyms.mask("user=bob from 10.1.2.3", 3)

    assert pseudonyms.mask(once, 3) == once


def test_version_numbers_and_timestamps_are_not_mistaken_for_addresses():
    text = "started version 1.2.3.4-rc at 2024-06-01T10:00:00Z build 12.0.1"

    assert pseudonyms.mask(text, 1).count("<ip:") <= 1  # 1.2.3.4 has the shape of an address; the rest must be untouched
    assert "2024-06-01T10:00:00Z" in pseudonyms.mask(text, 1)


def _upload_personal(client, headers):
    put(client, headers, [line(m, "ERROR", f"Login failed for user=alice from 203.0.113.77 contact alice@example.com attempt {m}") for m in range(8)])
    return create_incident(client, headers, title="Login failures", description="login failed for alice@example.com",
                           started_at="2024-06-01T10:05:00Z")


def test_the_evidence_shown_does_not_contain_raw_personal_data(client, admin_headers):
    incident = _upload_personal(client, admin_headers)

    text = str(evidence(client, admin_headers, incident["id"]))

    for value in ("203.0.113.77", "alice@example.com"):
        assert value not in text
    assert "<ip:" in text


def test_the_model_never_receives_raw_personal_data_and_the_answer_is_masked_too(client, admin_headers, monkeypatch):
    incident = _upload_personal(client, admin_headers)
    seen = {}

    async def fake(system, user, evid=None):
        seen["prompt"] = f"{system}\n{user}\n{evid}"
        return llm.LLMResult(text="The address 203.0.113.77 and alice@example.com failed [L1].", provider="stub", model="stub")

    monkeypatch.setattr(llm, "generate", fake)

    body = ask(client, admin_headers, incident["id"], "why did 203.0.113.77 fail to log in?").json()

    for value in ("203.0.113.77", "alice@example.com"):
        assert value not in seen["prompt"]
        assert value not in body["answer"]
        assert value not in body["question"]


def test_cluster_listing_masks_representative_messages(client, admin_headers):
    body = put(client, admin_headers, [line(m, "ERROR", f"Login failed for user=alice from 203.0.113.77 attempt {m}") for m in range(6)])
    document_id = body.get("document_id") or body.get("id")

    clusters = client.get(f"/logs/{document_id}/clusters", headers=admin_headers).json()["clusters"]

    assert clusters and "203.0.113.77" not in str(clusters)


def test_a_failed_sign_in_writes_no_username_address_or_password_to_the_application_log(client, caplog):
    caplog.set_level(logging.DEBUG)

    client.post("/auth/login", json={"username": "someone.private", "password": "Sup3r-secret-pass"})
    client.post("/auth/signup", json={"username": "x", "email": "private.person@example.org", "password": "short"})

    text = caplog.text
    for value in ("someone.private", "Sup3r-secret-pass", "private.person@example.org"):
        assert value not in text
