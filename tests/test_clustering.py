"""
Template normalisation: what must merge, what must stay apart, and the
identifiers used to follow one operation across services.
"""
import pytest

import clustering
from clustering import correlation_id, hash_template, template_hash, template_of


def same(*messages):
    templates = {template_of(m) for m in messages}
    assert len(templates) == 1, templates


def different(first, second):
    assert template_of(first) != template_of(second), template_of(first)


def test_numbers_durations_addresses_and_ids_merge():
    same("Redis timeout after 3000ms reading key cart:5724", "Redis timeout after 5000ms reading key cart:91")
    same("Login failed for user user12 from 10.1.2.3: invalid credentials", "Login failed for user user9981 from 192.168.0.44: invalid credentials")
    same("Order ORD-448155 completed in 2310 ms", "Order ORD-100200 completed in 4 ms")
    same("job 9f1c2e3d-0a1b-4c5d-8e9f-001122334455 failed", "job 00000000-1111-4222-8333-444455556666 failed")
    same("request req-55a35c7d6a06 timed out", "request req-ffffffffffff timed out")
    same("Deployment 2.5.3 rolled out to 3/8 pods", "Deployment 2.9.0 rolled out to 8/8 pods")
    same("connected at 2026-03-01T10:00:00Z from 10.0.0.1:5432", "connected at 2026-04-09 11:22:33,456 from 10.9.9.9:6000")
    same("cache hit ratio 93.5% size 12 MB", "cache hit ratio 41% size 900 KB")


@pytest.mark.parametrize("first,second", [
    ("Upstream returned 502 for charge ORD-1000", "Upstream returned 429 for charge ORD-1000"),
    ("provider error status=502 charge=ORD-1", "provider error status=504 charge=ORD-1"),
    ("worker exited with status 137", "worker exited with status 1"),
    ("ORA-00060: deadlock detected", "ORA-01555: snapshot too old"),
    ("failed with SQLSTATE[40001] on commit", "failed with SQLSTATE[23505] on commit"),
    ("Rate limit hit (429) while charging", "Rate limit hit (503) while charging"),
    ("GET /api/orders/1 504", "GET /api/orders/1 502"),
    ("500 handler error in OrderMapper", "404 handler error in OrderMapper"),
    ("killed by signal 9", "killed by signal 15"),
])
def test_values_that_change_the_meaning_are_kept(first, second):
    different(first, second)


def test_exception_types_and_operation_names_are_kept():
    different("Request failed in OrderMapper\nCaused by: java.lang.NullPointerException: x",
              "Request failed in OrderMapper\nCaused by: java.lang.IllegalStateException: x")
    different("Unhandled error\nTraceback (most recent call last):\n  File \"a.py\", line 3, in f\nKeyError: 'x'",
              "Unhandled error\nTraceback (most recent call last):\n  File \"a.py\", line 9, in f\nMemoryError")
    different("Slow command GET session:1 took 900 ms", "Slow command SET session:1 took 900 ms")
    different("Connection refused to redis", "Connection refused to postgres")


def test_stack_frames_do_not_split_a_cluster():
    one = "Unhandled error\nTraceback (most recent call last):\n  File \"a.py\", line 3, in f\nMemoryError: out of memory 10 MiB"
    two = "Unhandled error\nTraceback (most recent call last):\n  File \"b.py\", line 99, in g\nMemoryError: out of memory 900 MiB"
    same(one, two)


def test_quoted_words_are_kept_but_quoted_identifiers_are_masked():
    different('operation "charge" failed', 'operation "refund" failed')
    same('lookup "user-4411@example.test" failed', 'lookup "user-9@example.test" failed')


def test_paths_keep_their_shape_and_lose_their_ids():
    same("GET /api/orders/ORD-123456 200", "GET /api/orders/ORD-9 200")
    same("GET /api/cart/7546?x=1 200", "GET /api/cart/12?y=2 200")
    different("GET /api/cart/7546?x=1 200", "GET /api/cart/12 200")
    different("GET /api/orders/ORD-1 200", "GET /api/carts/ORD-1 200")


def test_known_limit_plain_word_names_are_not_recognised():
    """
    Usernames and hostnames that are ordinary words look like words, so these
    two messages are separate clusters. The cost is a split, never a wrong
    merge. Reported in docs/investigation.md.
    """
    different("user alice logged in", "user bob logged in")


def test_empty_and_blank_messages_have_no_template():
    assert template_hash("") is None
    assert template_hash("  \n \n") is None


def test_templates_are_bounded():
    assert len(template_of("word " * 500)) == clustering.MAX_TEMPLATE_CHARS


def test_hash_is_deterministic_versioned_and_distinguishes_templates():
    assert hash_template("a b c") == hash_template("a b c")
    assert hash_template("a b c") != hash_template("a b d")
    assert hash_template("x").startswith(f"v{clustering.TEMPLATE_VERSION}:")
    assert len(hash_template("x")) == len(clustering.HASH_PREFIX) + 16
    # A fixed value, so an accidental change to the hashing is noticed.
    assert hash_template("Redis timeout after <DUR>") == "v1:" + __import__("hashlib").sha256(b"Redis timeout after <DUR>").hexdigest()[:16]
    assert clustering.is_current(hash_template("x")) and not clustering.is_current("v0:abcdef0123456789") and not clustering.is_current(None)


def test_different_messages_with_one_template_share_a_hash():
    assert template_hash("took 10 ms") == template_hash("took 99 ms")


class TestCorrelationIds:
    def test_kinds_have_a_fixed_precedence_and_are_not_interchangeable(self):
        raw = "x request_id=req-1234567890 correlation_id=corr-1234567890 trace_id=trc-1234567890"
        assert correlation_id(raw) == "trace:trc-1234567890"
        assert correlation_id("request_id=abc12345678 correlation_id=zzz98765432") == "corr:zzz98765432"
        assert correlation_id("request_id=abc12345678") == "req:abc12345678"
        assert correlation_id("request_id=abc12345678") != correlation_id("trace_id=abc12345678")

    def test_json_logfmt_and_header_spellings(self):
        assert correlation_id('{"timestamp": "t", "request_id": "req-55a35c7d6a06"}') == "req:req-55a35c7d6a06"
        assert correlation_id("ts=1 level=info trace_id=4bf92f3577b34da6a3ce929d0e0e4736 msg=x") == "trace:4bf92f3577b34da6a3ce929d0e0e4736"
        assert correlation_id("X-Request-Id: 0f1e2d3c4b5a6978") == "req:0f1e2d3c4b5a6978"
        assert correlation_id("traceparent=00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01") == "trace:0af7651916cd43dd8448eb211c80319c"

    @pytest.mark.parametrize("raw", [
        "request_id=short1",                      # under 8 characters
        "request_id=abcdefghijkl",                # no digit
        "request_id=11111111",                    # one repeated character
    ])
    def test_values_that_cannot_identify_anything_are_ignored(self, raw):
        assert correlation_id(raw) is None

    def test_a_redaction_marker_is_never_an_identifier(self):
        assert correlation_id("request_id=[REDACTED:key_value] msg") is None
        assert correlation_id('"trace_id": "[REDACTED:key_value]"') is None

    def test_nothing_without_a_key(self):
        assert correlation_id("request req-1234567890 timed out") is None
        assert correlation_id(None) is None and correlation_id("") is None


def test_addresses_and_email_fragments_are_never_stored_as_identifiers():
    for raw in ["request_id=192.168.100.101 ok", "request_id=10.2.3.4", "trace_id=alice.smith2024@example.com x",
                "request_id=2001:db8:85a3:0:0:8a2e:370:7334", "corr_id=bob1234567@corp.example"]:
        assert clustering.correlation_id(raw) is None, raw
    assert clustering.correlation_id("request_id=req-7f3a91c2 from 10.1.2.3") == "req:req-7f3a91c2"


def test_templates_do_not_contain_addresses():
    template = clustering.template_of("login failed for alice@example.com from 10.1.2.3 via 2001:db8::1")
    assert "alice" not in template and "10.1.2.3" not in template and "example.com" not in template


def test_stored_values_fit_their_columns_for_any_template_version_and_id_kind():
    import models
    hash_limit = models.LogEntry.template_hash.type.length
    id_limit = models.LogEntry.correlation_id.type.length
    assert len("v999:" + "f" * 16) <= hash_limit
    assert len(clustering.hash_template("x")) <= hash_limit
    longest = clustering.correlation_id("trace_id=" + "a1b2c3d4" * 16)
    assert longest is not None and len(longest) <= id_limit
    assert len("trace:" + "a1b2c3d4" * 16) <= id_limit
