import base64
import json
import time
from collections import Counter
from datetime import datetime, timezone

import pytest

from log_parsing import (
    MAX_ENTRY_CHARS,
    MAX_LINE_CHARS,
    MAX_RECORD_CHARS,
    MAX_RECORD_LINES,
    UNKNOWN,
    is_continuation,
    is_sensitive_key,
    iter_records,
    normalize_level,
    parse_lines,
    parse_timestamp,
    redact_text,
    redact_value,
)

NOW = datetime(2024, 7, 1, tzinfo=timezone.utc)

# Secret-shaped values are assembled at runtime so no literal token is committed.
PASSWORD = "hunter2-" + "not-real"
TOKEN = "tok" + "A1b2C3d4E5f6G7h8"
JWT = ".".join(["ey" + "JhbGciOiJIUzI1NiJ9", "eyJzdWIiOiIxMjMifQ", "c2lnbmF0dXJlLXRlc3Q"])
AWS_KEY = "AKIA" + "IOSFODNN7" + "EXAMPLE"
GITHUB_TOKEN = "gh" + "p_" + "A" * 36
PEM_BEGIN = "-----BEGIN " + "RSA PRIVATE KEY-----"
PEM_END = "-----END " + "RSA PRIVATE KEY-----"
PEM_BODY = ["MIIBOgIBAAJBAK" + str(i) * 20 for i in range(3)]


def parse(text, **kwargs):
    return list(parse_lines(text.splitlines(), now=NOW, **kwargs))


def parse_one(text, **kwargs):
    records = parse(text, **kwargs)
    assert len(records) == 1
    return records[0]


# Levels

@pytest.mark.parametrize(
    "raw, expected",
    [
        ("trace", "DEBUG"), ("DEBUG", "DEBUG"), ("dbg", "DEBUG"), ("verbose", "DEBUG"),
        ("info", "INFO"), ("Information", "INFO"), ("NOTICE", "INFO"),
        ("warn", "WARN"), ("WARNING", "WARN"), ("[Warning]", "WARN"),
        ("error", "ERROR"), ("ERR", "ERROR"), ("severe", "ERROR"), ("ERROR:", "ERROR"),
        ("fatal", "FATAL"), ("CRITICAL", "FATAL"), ("crit", "FATAL"), ("panic", "FATAL"),
    ],
)
def test_known_levels_are_normalised_and_original_kept(raw, expected):
    assert normalize_level(raw) == (expected, raw)


@pytest.mark.parametrize("raw", [None, "", "   ", "[]", True])
def test_missing_level_is_unknown_without_original(raw):
    assert normalize_level(raw) == (UNKNOWN, None)


@pytest.mark.parametrize("raw", ["NOTE", "verbose2", "5", 30, 3.5])
def test_unrecognised_level_is_unknown_but_original_is_kept(raw):
    level, original = normalize_level(raw)
    assert level == UNKNOWN
    assert original == str(raw)


@pytest.mark.parametrize(
    "raw, scale, expected",
    [
        (30, "pino", "INFO"), (60, "pino", "FATAL"),
        (30, "python", "WARN"), ("40", "python", "ERROR"),
        (3, "syslog", "ERROR"), (7, "syslog", "DEBUG"), (0, "syslog", "FATAL"),
        (99, "python", UNKNOWN),
    ],
)
def test_numeric_levels_need_a_known_convention(raw, scale, expected):
    assert normalize_level(raw, scale)[0] == expected


def test_original_level_is_capped():
    assert len(normalize_level("X" * 100)[1]) == 32


# Timestamps

@pytest.mark.parametrize(
    "value, expected, assumed_utc",
    [
        ("2024-06-01T10:42:11Z", datetime(2024, 6, 1, 10, 42, 11, tzinfo=timezone.utc), False),
        ("2024-06-01T12:42:11+02:00", datetime(2024, 6, 1, 10, 42, 11, tzinfo=timezone.utc), False),
        ("2024-06-01 05:42:11-0500", datetime(2024, 6, 1, 10, 42, 11, tzinfo=timezone.utc), False),
        ("2024-06-01T10:42:11.123456789Z", datetime(2024, 6, 1, 10, 42, 11, 123456, tzinfo=timezone.utc), False),
        ("2024-06-01 10:42:11,123", datetime(2024, 6, 1, 10, 42, 11, 123000, tzinfo=timezone.utc), True),
        ("01/Jun/2024:10:42:11 +0000", datetime(2024, 6, 1, 10, 42, 11, tzinfo=timezone.utc), False),
        (1717238531, datetime(2024, 6, 1, 10, 42, 11, tzinfo=timezone.utc), False),
        (1717238531000, datetime(2024, 6, 1, 10, 42, 11, tzinfo=timezone.utc), False),
        ("1717238531", datetime(2024, 6, 1, 10, 42, 11, tzinfo=timezone.utc), False),
    ],
)
def test_timestamps_become_aware_utc(value, expected, assumed_utc):
    assert parse_timestamp(value, NOW) == (expected, assumed_utc)


@pytest.mark.parametrize(
    "value",
    [None, True, "yesterday", "2024-13-01T00:00:00Z", "1999-12-31T23:59:59Z",
     "2024-07-03T00:00:00Z", "01/Foo/2024:10:42:11 +0000", 10**20],
)
def test_bad_or_implausible_timestamps_are_rejected(value):
    assert parse_timestamp(value, NOW) == (None, False)


# Redaction of free text

@pytest.mark.parametrize(
    "text, kind, secret",
    [
        (f"Authorization: Bearer {TOKEN}", "auth_header", TOKEN),
        (f"proxy-authorization=Basic {TOKEN}", "auth_header", TOKEN),
        (f"retrying with bearer {TOKEN}", "auth_header", TOKEN),
        (f"Cookie: sid={TOKEN}; theme=dark", "cookie", TOKEN),
        (f"connect postgres://app:{PASSWORD}@db:5432/shop", "url_credentials", PASSWORD),
        (f"session {JWT} expired", "jwt", JWT),
        (f"pushed with {GITHUB_TOKEN}", "provider_token", GITHUB_TOKEN),
        (f"aws key {AWS_KEY} rejected", "aws_key", AWS_KEY),
        (f"login failed password={PASSWORD}", "key_value", PASSWORD),
        (f"api_key: {TOKEN}", "key_value", TOKEN),
        (f"GET /pay?user=7&access_token={TOKEN}&page=2", "key_value", TOKEN),
    ],
)
def test_each_secret_kind_is_masked_and_counted(text, kind, secret):
    redacted, counts = redact_text(text)

    assert secret not in redacted
    assert f"[REDACTED:{kind}]" in redacted
    assert counts[kind] >= 1


def test_masking_keeps_the_surrounding_text():
    redacted, _ = redact_text(f"GET /pay?user=7&access_token={TOKEN}&page=2 from postgres://app:{PASSWORD}@db")

    assert redacted == (
        "GET /pay?user=7&access_token=[REDACTED:key_value]&page=2 "
        "from postgres://app:[REDACTED:url_credentials]@db"
    )


def test_quoted_secrets_keep_their_quotes():
    redacted, _ = redact_text(f"password=\"{PASSWORD} with spaces\" secret='{TOKEN}' user=ann")

    assert redacted == "password=\"[REDACTED:key_value]\" secret='[REDACTED:key_value]' user=ann"


def test_escaped_quotes_inside_a_secret_do_not_leak_the_rest():
    redacted, counts = redact_text(r'password="ab\"cd ef" next=1')

    assert redacted == 'password="[REDACTED:key_value]" next=1'
    assert counts["key_value"] == 1


def test_unterminated_quoted_secret_is_masked_to_end_of_line():
    redacted, _ = redact_text(f'password="{PASSWORD} and more')

    assert PASSWORD not in redacted
    assert "and more" not in redacted


def test_secret_inside_a_quoted_message_is_found():
    redacted, counts = redact_text(f'msg="login failed password={PASSWORD}" user=ann')

    assert redacted == 'msg="login failed password=[REDACTED:key_value]" user=ann'
    assert counts["key_value"] == 1


def test_json_inside_free_text_stays_valid_json():
    payload = json.dumps({"user": "ann", "password": PASSWORD, "nested": {"api_key": TOKEN}})
    redacted, counts = redact_text(f"request body {payload}")

    body = json.loads(redacted.removeprefix("request body "))
    assert body == {
        "user": "ann",
        "password": "[REDACTED:key_value]",
        "nested": {"api_key": "[REDACTED:key_value]"},
    }
    assert counts["key_value"] == 2


@pytest.mark.parametrize(
    "text",
    [
        "tokens_used=512 max_tokens: 20 token_count=3",
        "user ann@example.com connected from 10.0.0.12",
        "Authorization failed for user ann",
        "GET http://shop:8080/api/cart 200",
        "bearer token was rejected",
        "secret_name=db-primary passwordless=true",
    ],
)
def test_ordinary_text_is_left_alone(text):
    assert redact_text(text) == (text, Counter())


def test_redacting_twice_changes_nothing_more():
    once, _ = redact_text(f"Authorization: Bearer {TOKEN} password={PASSWORD} {JWT}")
    twice, counts = redact_text(once)

    assert twice == once
    assert counts == Counter()


def test_known_limitation_secrets_in_prose_are_not_found():
    # Redaction is pattern-based: it reduces exposure, it does not guarantee it.
    text = f"the new password is {PASSWORD}"
    assert redact_text(text)[0] == text


def test_redaction_is_fast_on_hostile_input():
    hostile = [
        'a="' * 30_000,
        "password=" * 20_000,
        "Authorization:" + " " * 100_000,
        "x" * 200_000,
        "ey" + "J" + "a" * 100_000 + "." * 3,
        "http://" + "u" * 50_000 + ":" + "p" * 50_000,
        PEM_BEGIN + "A" * 100_000,
    ]
    started = time.perf_counter()
    for text in hostile:
        redact_text(text)
    assert time.perf_counter() - started < 1.0


# Redaction of decoded JSON

@pytest.mark.parametrize(
    "key, sensitive",
    [
        ("password", True), ("X-Api-Key", True), ("client_secret", True), ("csrfToken", True),
        ("AWS_SECRET_ACCESS_KEY", True), ("Set-Cookie", True), ("session_id", True),
        ("tokens", True), ("api_tokens", True), ("client_secrets", True), ("passwords", True),
        ("tokens_used", False), ("secret_name", False), ("secrets_count", False),
        ("passwordless", False), ("user", False), ("session_duration", False),
    ],
)
def test_sensitive_keys(key, sensitive):
    assert is_sensitive_key(key) is sensitive


def test_nested_objects_lists_and_metadata_are_redacted():
    event = {
        "http": {
            "headers": {"Authorization": f"Bearer {TOKEN}", "X-Api-Key": TOKEN, "accept": "json"},
            "query": f"page=2&token={TOKEN}",
        },
        "items": [{"password": PASSWORD}, f"forwarded {JWT}", 42],
        "metadata": {"labels": ["prod", f"key {AWS_KEY}"]},
        "user": "ann",
    }

    redacted, counts = redact_value(event)

    assert redacted == {
        "http": {
            "headers": {
                "Authorization": "[REDACTED:key_value]",
                "X-Api-Key": "[REDACTED:key_value]",
                "accept": "json",
            },
            "query": "page=2&token=[REDACTED:key_value]",
        },
        "items": [{"password": "[REDACTED:key_value]"}, "forwarded [REDACTED:jwt]", 42],
        "metadata": {"labels": ["prod", "key [REDACTED:aws_key]"]},
        "user": "ann",
    }
    assert counts == Counter({"key_value": 4, "jwt": 1, "aws_key": 1})
    assert json.loads(json.dumps(redacted)) == redacted


def test_sensitive_key_masks_a_whole_object_or_list():
    redacted, counts = redact_value({"credentials": {"user": "ann", "pass": PASSWORD}, "tokens": None,
                                     "api_tokens": [TOKEN, TOKEN]})

    assert redacted == {"credentials": "[REDACTED:key_value]", "tokens": None,
                        "api_tokens": "[REDACTED:key_value]"}
    assert counts["key_value"] == 2


@pytest.mark.parametrize(
    "key, value",
    [
        ("token", TOKEN), ("tokens", [TOKEN]), ("api_token", TOKEN), ("api_tokens", f"{TOKEN},{TOKEN}"),
        ("secret", PASSWORD), ("secrets", {"db": PASSWORD}), ("password", PASSWORD), ("passwords", [PASSWORD]),
        ("apiKey", TOKEN), ("api_keys", [TOKEN]), ("cookies", {"sid": TOKEN}), ("sessions", [TOKEN]),
        ("otp", 123456), ("token", 987654321),
    ],
)
def test_singular_and_plural_sensitive_keys_are_masked(key, value):
    redacted, counts = redact_value({key: value})
    assert redacted == {key: "[REDACTED:key_value]"}
    assert counts["key_value"] == 1


@pytest.mark.parametrize(
    "event",
    [
        {"tokens_used": 512},
        {"tokens_used": "512"},
        {"max_tokens": 500},
        {"prompt_tokens": 120, "completion_tokens": "80"},
        {"secrets_count": 3},
    ],
)
def test_counts_under_plural_or_unrelated_keys_are_kept(event):
    assert redact_value(event) == (event, Counter())


def test_plural_keys_in_text_follow_the_same_rule():
    redacted, counts = redact_text(f"api_tokens={TOKEN} max_tokens=500 tokens_used=12 secrets: {PASSWORD}")

    assert redacted == "api_tokens=[REDACTED:key_value] max_tokens=500 tokens_used=12 secrets: [REDACTED:key_value]"
    assert counts["key_value"] == 2


def test_empty_values_under_sensitive_keys_are_kept_and_not_counted():
    redacted, counts = redact_value({"password": "", "token": None, "secret": {}})
    assert redacted == {"password": "", "token": None, "secret": {}}
    assert counts == Counter()


def test_deep_nesting_is_cut_off():
    deep = PASSWORD
    for _ in range(40):
        deep = {"inner": deep}

    redacted, _ = redact_value(deep)

    assert "[TRUNCATED:depth]" in json.dumps(redacted)
    assert PASSWORD not in json.dumps(redacted)


# Grouping lines into records

def records(text, stats=None):
    return list(iter_records(text.splitlines(), stats))


def test_python_traceback_joins_the_error_line():
    text = (
        "2024-06-01 10:42:11,001 - payments - ERROR - Charge failed\n"
        "Traceback (most recent call last):\n"
        '  File "pay.py", line 10, in charge\n'
        "    client.post(url)\n"
        "requests.exceptions.ReadTimeout: read timed out\n"
        "2024-06-01 10:42:12,000 - payments - INFO - Retrying\n"
    )

    grouped = records(text)

    assert [len(r.lines) for r in grouped] == [5, 1]
    assert grouped[1].line_number == 6


def test_chained_tracebacks_with_blank_lines_stay_together():
    text = (
        "2024-06-01T10:00:00Z ERROR boom\n"
        "Traceback (most recent call last):\n"
        '  File "a.py", line 1, in f\n'
        "KeyError: 'x'\n"
        "\n"
        "During handling of the above exception, another exception occurred:\n"
        "\n"
        "Traceback (most recent call last):\n"
        '  File "a.py", line 3, in f\n'
        "ValueError: bad\n"
    )
    stats = Counter()

    grouped = records(text, stats)

    assert len(grouped) == 1
    assert len(grouped[0].lines) == 8
    assert stats["blank_lines"] == 2


def test_java_exception_and_frames_join_the_log_line():
    text = (
        "2024-06-01T10:00:00Z ERROR [checkout] Payment failed\n"
        "java.net.SocketTimeoutException: Read timed out\n"
        "\tat com.shop.Gateway.charge(Gateway.java:42)\n"
        "Caused by: java.io.IOException: reset\n"
        "\tat com.shop.Net.read(Net.java:7)\n"
        "\t... 5 more\n"
        "2024-06-01T10:00:01Z INFO [checkout] ok\n"
    )

    assert [len(r.lines) for r in records(text)] == [6, 1]


def test_malformed_lines_are_never_merged():
    text = (
        "2024-06-01T10:00:00Z INFO started\n"
        "garbage line with no structure\n"
        "RuntimeError: looks like an exception but no frames follow\n"
        "2024-06-01T10:00:01Z INFO done\n"
    )

    assert [r.lines for r in records(text)] == [[line] for line in text.splitlines()]


def test_a_leading_continuation_line_becomes_its_own_record():
    grouped = records("    orphan indented line\n2024-06-01T10:00:00Z INFO ok\n")
    assert [len(r.lines) for r in grouped] == [1, 1]


def test_indented_timestamped_line_starts_a_new_record():
    grouped = records("2024-06-01T10:00:00Z INFO a\n  2024-06-01T10:00:01Z INFO b\n")
    assert len(grouped) == 2


def test_line_bound_starts_an_overflow_record_without_dropping_lines():
    extra = MAX_RECORD_LINES + 50
    text = "2024-06-01T10:00:00Z ERROR huge\n" + "".join(f"    frame {i}\n" for i in range(extra))
    stats = Counter()

    grouped = records(text, stats)

    assert [len(r.lines) for r in grouped] == [MAX_RECORD_LINES, 51]
    assert [r.overflow for r in grouped] == [False, True]
    assert stats["overflow_records"] == 1
    assert sum(len(r.lines) for r in grouped) == extra + 1


def test_character_bound_starts_an_overflow_record():
    line = "    " + "x" * 996
    text = "2024-06-01T10:00:00Z ERROR wide\n" + (line + "\n") * 100

    grouped = records(text)

    assert len(grouped) == 2
    assert all(r.chars <= MAX_RECORD_CHARS for r in grouped)


def test_nul_characters_are_replaced():
    assert records("2024-06-01T10:00:00Z INFO a\x00b\n")[0].lines == ["2024-06-01T10:00:00Z INFO a�b"]


@pytest.mark.parametrize(
    "line, in_traceback, next_line, expected",
    [
        ("    at x", False, None, True),
        ("Caused by: x", False, None, True),
        ("... 12 more", False, None, True),
        ("ValueError: bad", True, None, True),
        ("ValueError: bad", False, None, False),
        ("java.lang.IllegalStateException: boom", False, "\tat a.b(C.java:1)", True),
        ("Error count rose", True, None, False),
        ("plain text", True, None, False),
    ],
)
def test_continuation_rules(line, in_traceback, next_line, expected):
    assert is_continuation(line, in_traceback, next_line) is expected


# Parsing records

def test_json_line_maps_fields_and_keeps_the_rest_as_attributes():
    line = json.dumps({
        "ts": "2024-06-01T10:42:11Z", "level": "warning", "msg": "slow upstream",
        "service": {"name": "Checkout", "version": "1.2"}, "trace_id": "abc", "http": {"status": 504},
    })

    record = parse_one(line)

    assert record.format == "json"
    assert record.parse_status == "parsed"
    assert record.timestamp == datetime(2024, 6, 1, 10, 42, 11, tzinfo=timezone.utc)
    assert (record.level, record.original_level) == ("WARN", "warning")
    assert record.message == "slow upstream"
    assert record.service == "checkout"
    assert record.attributes == {"service": {"version": "1.2"}, "trace_id": "abc", "http": {"status": 504}}
    assert record.flags == set()


def test_json_secrets_are_redacted_and_raw_is_still_valid_json():
    line = json.dumps({
        "time": 1717238531000, "level": 50, "message": f"auth with Bearer {TOKEN}",
        "request": {"headers": {"cookie": f"sid={TOKEN}"}, "body": {"password": PASSWORD}},
        "note": 'quote " and backslash \\ and newline \n kept',
    })

    record = parse_one(line)

    assert TOKEN not in record.raw + record.message + json.dumps(record.attributes)
    assert PASSWORD not in record.raw
    raw = json.loads(record.raw)
    assert raw["request"] == {"headers": {"cookie": "[REDACTED:key_value]"},
                              "body": {"password": "[REDACTED:key_value]"}}
    assert raw["note"] == 'quote " and backslash \\ and newline \n kept'
    assert record.message == "auth with Bearer [REDACTED:auth_header]"
    assert record.level == "ERROR"
    assert record.timestamp == datetime(2024, 6, 1, 10, 42, 11, tzinfo=timezone.utc)
    assert record.redactions == Counter({"key_value": 2, "auth_header": 1})


def test_json_secret_with_escaped_characters_is_fully_removed():
    secret = 'pa"ss\\word\n' + PASSWORD
    record = parse_one(json.dumps({"msg": "login", "password": secret}))

    assert PASSWORD not in record.raw
    assert json.loads(record.raw)["password"] == "[REDACTED:key_value]"


def test_json_without_message_uses_the_whole_redacted_object():
    record = parse_one(json.dumps({"ts": "2024-06-01T10:42:11Z", "token": TOKEN}))
    assert json.loads(record.message) == {"ts": "2024-06-01T10:42:11Z", "token": "[REDACTED:key_value]"}


def test_json_nan_is_stored_as_text():
    record = parse_one('{"msg": "ratio", "value": NaN}')
    assert record.attributes == {"value": "NaN"}
    assert json.loads(record.raw)["value"] == "NaN"


@pytest.mark.parametrize("line", ["[1, 2, 3]", f"{{not json password={PASSWORD}"])
def test_lines_that_are_not_json_objects_fall_back(line):
    record = parse_one(line)
    assert record.format == "unparsed"
    assert PASSWORD not in record.raw


def test_plain_text_with_level_and_service():
    record = parse_one("2024-06-01T10:42:11.500Z ERROR [checkout] Payment gateway timeout")

    assert (record.format, record.level, record.service) == ("text", "ERROR", "checkout")
    assert record.message == "Payment gateway timeout"
    assert record.timestamp.microsecond == 500000


def test_python_logging_format():
    record = parse_one("2024-06-01 10:42:11,123 - payments.api - WARNING - Slow response")

    assert (record.level, record.original_level) == ("WARN", "WARNING")
    assert record.service == "payments.api"
    assert record.message == "Slow response"
    assert "timestamp_assumed_utc" in record.flags


def test_text_without_level_and_with_unknown_bracketed_level():
    no_level = parse_one("2024-06-01T10:42:11Z User 123 logged in")
    note = parse_one("2024-06-01T10:42:11Z [NOTE] cache warmed")

    assert (no_level.level, no_level.original_level, no_level.message) == (UNKNOWN, None, "User 123 logged in")
    assert (note.level, note.original_level, note.message) == (UNKNOWN, "NOTE", "cache warmed")


def test_access_log_line():
    line = (
        f'10.0.0.5 - - [01/Jun/2024:10:42:11 +0000] "GET /api/checkout?token={TOKEN} HTTP/1.1" '
        '502 157 "-" "curl/8.0"'
    )

    record = parse_one(line, default_service="nginx")

    assert (record.format, record.level, record.service) == ("access", "ERROR", "nginx")
    assert record.original_level is None
    assert record.flags == {"level_inferred", "service_default"}
    assert record.message == "GET /api/checkout?token=[REDACTED:key_value] 502"
    assert record.attributes == {
        "client_ip": "10.0.0.5", "method": "GET", "path": "/api/checkout?token=[REDACTED:key_value]",
        "status": 502, "bytes": 157, "user_agent": "curl/8.0",
    }
    assert TOKEN not in record.raw


def test_logfmt_line():
    record = parse_one(
        f'ts=2024-06-01T10:42:11Z level=warn service=cart msg="slow redis call" ms=812 password={PASSWORD}'
    )

    assert (record.format, record.level, record.service, record.message) == ("logfmt", "WARN", "cart", "slow redis call")
    assert record.attributes == {"ms": "812", "password": "[REDACTED:key_value]"}
    assert record.redactions == Counter({"key_value": 1})


def test_unparsed_line_is_kept_as_is():
    record = parse_one("%%% totally unstructured %%%")

    assert (record.format, record.parse_status, record.level) == ("unparsed", "unparsed", UNKNOWN)
    assert record.message == record.raw == "%%% totally unstructured %%%"
    assert record.timestamp is None
    assert record.flags == set()


@pytest.mark.parametrize(
    "line, flag",
    [
        ("level=info msg=hello", "timestamp_missing"),
        ("ts=yesterday level=info msg=hello", "timestamp_invalid"),
        ("2024-06-01 10:42:11 INFO hello", "timestamp_assumed_utc"),
    ],
)
def test_timestamp_flags(line, flag):
    assert flag in parse_one(line).flags


def test_service_falls_back_to_the_upload_default_and_must_be_clean():
    assert parse_one("2024-06-01T10:42:11Z INFO hi", default_service="Cart").service == "cart"
    assert parse_one("2024-06-01T10:42:11Z INFO hi", default_service="bad service!").service is None


def test_default_service_is_flagged_and_also_applies_to_unparsed_records():
    explicit = parse_one("2024-06-01T10:42:11Z INFO [checkout] hi", default_service="nginx")
    defaulted = parse_one("2024-06-01T10:42:11Z INFO hi", default_service="nginx")
    unparsed = parse_one("%%% garbage %%%", default_service="nginx")
    invalid_default = parse_one("%%% garbage %%%", default_service="bad service!")

    assert (explicit.service, "service_default" in explicit.flags) == ("checkout", False)
    assert (defaulted.service, "service_default" in defaulted.flags) == ("nginx", True)
    assert (unparsed.service, unparsed.parse_status, unparsed.flags) == ("nginx", "unparsed", {"service_default"})
    assert (invalid_default.service, invalid_default.flags) == (None, set())


def test_only_status_derived_levels_lose_their_original():
    text = parse_one("2024-06-01T10:42:11Z warning disk 91% full")
    json_record = parse_one('{"level": 40, "msg": "x"}')

    assert (text.level, text.original_level, "level_inferred" in text.flags) == ("WARN", "warning", False)
    assert (json_record.level, json_record.original_level) == ("WARN", "40")


def test_traceback_record_keeps_the_trace_in_the_message():
    text = (
        "2024-06-01 10:42:11,001 - payments - ERROR - Charge failed\n"
        "Traceback (most recent call last):\n"
        f"  File \"pay.py\", line 10, in charge headers={{'Authorization': 'Bearer {TOKEN}'}}\n"
        "requests.exceptions.ReadTimeout: read timed out\n"
    )

    record = parse_one(text)

    assert record.level == "ERROR"
    assert record.line_count == 4
    assert "multiline" in record.flags
    assert record.message.startswith("Charge failed\nTraceback (most recent call last):")
    assert record.message.endswith("ReadTimeout: read timed out")
    assert TOKEN not in record.message + record.raw


def test_multi_line_private_key_is_one_masked_record():
    text = "\n".join(["2024-06-01T10:42:11Z ERROR loaded key", PEM_BEGIN, *PEM_BODY, PEM_END,
                      "2024-06-01T10:42:12Z INFO next"])

    first, second = parse(text)

    assert first.message == "loaded key\n[REDACTED:private_key]"
    assert not any(body in first.raw for body in PEM_BODY)
    assert first.redactions["private_key"] == 1
    assert second.message == "next"


def test_private_key_split_by_the_record_bound_is_masked_in_every_part():
    body = [f"MIIKEYLINE{i:04d}" + "Q" * 40 for i in range(MAX_RECORD_LINES + 100)]
    text = "\n".join(["2024-06-01T10:42:11Z ERROR dumped key", PEM_BEGIN, *body, PEM_END,
                      "after the key", "2024-06-01T10:42:12Z INFO next"])

    parsed = parse(text)

    everything = "\n".join(r.raw + r.message for r in parsed)
    assert not any(line in everything for line in body)
    assert [r.parse_status for r in parsed] == ["parsed", "continuation_overflow", "unparsed", "parsed"]
    assert parsed[1].message == "[REDACTED:private_key]"
    assert parsed[2].message == "after the key"


def test_unterminated_private_key_ends_at_the_next_timestamped_record():
    text = "\n".join([PEM_BEGIN, *PEM_BODY, "2024-06-01T10:42:12Z INFO next line is fine"])

    key, following = parse(text)

    assert key.message == "[REDACTED:private_key]"
    assert following.message == "next line is fine"


def test_redaction_happens_before_truncation():
    # The cut falls in the middle of the secret. Masking first means no part of it survives.
    prefix = "x" * (MAX_ENTRY_CHARS - 20)
    record = parse_one(f"2024-06-01T10:42:11Z INFO {prefix} password={PASSWORD}")

    assert "truncated" in record.flags
    assert len(record.message) == len(record.raw) == MAX_ENTRY_CHARS
    assert PASSWORD[:6] not in record.message + record.raw


def test_oversized_attributes_are_shortened_and_stay_valid_json():
    record = parse_one(json.dumps({"msg": "big", "blob": "y" * (MAX_ENTRY_CHARS + 10), "kept": 1}))

    attributes_json = json.dumps(record.attributes)
    assert len(attributes_json) <= MAX_ENTRY_CHARS
    assert record.attributes["kept"] == 1
    assert record.attributes["blob"].endswith("[TRUNCATED]")
    assert "truncated" in record.flags


def test_redaction_counts_never_contain_secret_values():
    record = parse_one(f"2024-06-01T10:42:11Z INFO password={PASSWORD} {JWT}")
    assert record.redactions == Counter({"key_value": 1, "jwt": 1})
    assert PASSWORD not in repr(record.redactions)


def test_parse_lines_reports_line_statistics():
    stats = Counter()
    text = "2024-06-01T10:00:00Z ERROR x\n    frame\n\n2024-06-01T10:00:01Z INFO y\n"

    parsed = list(parse_lines(text.splitlines(), now=NOW, stats=stats))

    assert [r.line_number for r in parsed] == [1, 4]
    assert stats == Counter({"physical_lines": 4, "blank_lines": 1, "merged_lines": 1})


# Sensitive keys mask any value type

@pytest.mark.parametrize(
    "event",
    [
        {"api_tokens": 5}, {"tokens": 12}, {"secrets": 3}, {"passwords": ["a", "b"]},
        {"auth_tokens": {"primary": "x"}}, {"client_secrets": [{"id": 1}]}, {"password": 1234},
        {"api_key": 3.5}, {"secret": True}, {"session_tokens": "512"},
    ],
)
def test_sensitive_keys_mask_every_value_type(event):
    (key,) = event
    redacted, counts = redact_value(event)
    assert redacted == {key: "[REDACTED:key_value]"}
    assert counts["key_value"] == 1


def test_null_under_a_sensitive_key_is_kept():
    assert redact_value({"api_tokens": None, "password": None}) == (
        {"api_tokens": None, "password": None}, Counter()
    )


def test_numeric_plural_keys_in_text_are_masked_but_named_metrics_are_kept():
    redacted, counts = redact_text("api_tokens=5 secrets: 3 max_tokens=500 prompt_tokens: 12 tokens_used=7")

    assert redacted == (
        "api_tokens=[REDACTED:key_value] secrets: [REDACTED:key_value] "
        "max_tokens=500 prompt_tokens: 12 tokens_used=7"
    )
    assert counts["key_value"] == 2


# Oversized structured records

def test_oversized_json_record_stays_valid_and_secret_free():
    line = json.dumps({
        "msg": "export finished", "blob": "y" * (MAX_ENTRY_CHARS * 2),
        "password": PASSWORD, "note": f"token={TOKEN}", "nested": {"text": "z" * 30_000},
    })

    record = parse_one(line)

    raw = json.loads(record.raw)
    assert len(record.raw) <= MAX_ENTRY_CHARS
    assert raw["password"] == "[REDACTED:key_value]"
    assert raw["note"] == "token=[REDACTED:key_value]"
    assert raw["blob"].endswith("[TRUNCATED]")
    assert PASSWORD not in record.raw + json.dumps(record.attributes)
    assert TOKEN not in record.raw + json.dumps(record.attributes)
    assert "truncated" in record.flags
    assert record.message == "export finished"


def test_json_with_too_many_keys_collapses_to_a_valid_marker():
    record = parse_one(json.dumps({f"k{i}": i for i in range(4000)} | {"msg": "wide"}))

    assert json.loads(record.raw) == {"_truncated": True}
    assert record.attributes == {"_truncated": True}
    assert "truncated" in record.flags


def test_oversized_json_without_message_uses_valid_shortened_json():
    record = parse_one(json.dumps({"ts": "2024-06-01T10:42:11Z", "payload": "p" * (MAX_ENTRY_CHARS * 2)}))

    assert json.loads(record.message)["payload"].endswith("[TRUNCATED]")
    assert len(record.message) <= MAX_ENTRY_CHARS
    assert record.message == record.raw


def test_json_record_with_continuation_keeps_its_json_part_valid():
    line = json.dumps({"msg": "failed", "blob": "b" * (MAX_ENTRY_CHARS * 2)})
    text = line + "\n" + "\n".join(f"    at frame{i}" for i in range(50))

    record = parse_one(text)

    json_part, _, continuation = record.raw.partition("\n")
    assert json.loads(json_part)["msg"] == "failed"
    assert continuation.startswith("    at frame0")
    assert len(record.raw) <= MAX_ENTRY_CHARS


# Indented records are not merged

@pytest.mark.parametrize(
    "indented, expected_format",
    [
        ("    2024-06-01T10:42:12Z INFO [cart] second", "text"),
        ("\t2024-06-01 10:42:12,000 - cart - INFO - second", "text"),
        ('  {"ts": "2024-06-01T10:42:12Z", "level": "info", "msg": "second"}', "json"),
        ('  10.0.0.5 - - [01/Jun/2024:10:42:12 +0000] "GET / HTTP/1.1" 200 5', "access"),
        ("  ts=2024-06-01T10:42:12Z level=info msg=second", "logfmt"),
    ],
)
def test_indented_standalone_records_are_not_merged(indented, expected_format):
    first, second = parse(f"2024-06-01T10:42:11Z ERROR first\n{indented}")

    assert first.message == "first"
    assert (second.format, second.parse_status) == (expected_format, "parsed")
    assert second.timestamp == datetime(2024, 6, 1, 10, 42, 12, tzinfo=timezone.utc)


def test_indented_non_record_lines_still_merge():
    record = parse_one("2024-06-01T10:42:11Z ERROR first\n    detail: connection reset")
    assert record.message == "first\n    detail: connection reset"


# Credentials whose value is on the next line

def test_value_after_a_dangling_password_key_is_joined_and_masked():
    record = parse_one(f"2024-06-01T10:42:11Z ERROR login failed, password:\n{PASSWORD}")

    assert PASSWORD not in record.message + record.raw
    assert record.message == "login failed, password:\n[REDACTED:key_value]"
    assert record.redactions == Counter({"key_value": 1})


@pytest.mark.parametrize(
    "text, secret",
    [
        (f"2024-06-01T10:42:11Z WARN sending header Authorization:\nBearer {TOKEN}", TOKEN),
        (f'2024-06-01T10:42:11Z INFO config "api_key": \n"{TOKEN}"', TOKEN),
        (f"2024-06-01T10:42:11Z INFO db password =\n\n   {PASSWORD}", PASSWORD),
        (f"%%% unparsed line ending in client_secret:\n{TOKEN}", TOKEN),
    ],
)
def test_dangling_credentials_are_masked(text, secret):
    record = parse_one(text)
    assert secret not in record.message + record.raw


def test_non_sensitive_dangling_key_does_not_join_the_next_line():
    assert len(parse("2024-06-01T10:42:11Z ERROR reason:\nunrelated garbage")) == 2


def test_known_limitation_value_that_looks_like_a_record_is_not_joined():
    # A value line shaped like a new log record starts its own record instead.
    first, second = parse("2024-06-01T10:42:11Z INFO password:\n2024-06-01T10:42:12Z INFO next")
    assert (first.message, second.message) == ("password:", "next")


# Malformed and hostile JSON never raises

@pytest.mark.parametrize(
    "line",
    [
        '{"a":',
        "{" * 50_000,
        '{"a": ' * 3_000,
        '{"a":' * 5_000 + "1" + "}" * 5_000,
        '{"a":' * 500 + json.dumps(PASSWORD) + "}" * 500,
        '{"a": 1e999, "b": NaN, "c": -Infinity}',
        '{"a": "\\ud800 lone surrogate", "\\udfff": 1}',
        '{"a": ' + "9" * 5_000 + "}",
        '{"level": {"x": 1}, "ts": [1], "msg": {"k": "v"}, "service": {"name": 5}}',
        '{"msg": null}',
        "{}",
        '{"msg": "x"} trailing text',
        '\ufeff{"msg": "bom"}',
        '{"password": {"nested": {"deeper": "' + PASSWORD + '"}}}',
    ],
    ids=lambda line: repr(line[:20]),
)
def test_malformed_or_hostile_json_is_handled(line):
    (record,) = parse(line)

    record.raw.encode("utf-8")
    record.message.encode("utf-8")
    json.dumps(record.attributes, ensure_ascii=False).encode("utf-8")
    if record.format == "json":
        json.loads(record.raw)
    assert PASSWORD not in record.raw + record.message
    assert len(record.raw) <= MAX_ENTRY_CHARS


# Secret shapes that used to get through

SYNTHETIC = "FAKE" + "secret123"
BASIC_TOKEN = base64.b64encode(f"fake:{SYNTHETIC}".encode()).decode()
SK_KEY = "sk-" + "ant-api03-" + "F" * 40


@pytest.mark.parametrize(
    "text, secret",
    [
        (f"run --password={SYNTHETIC}", SYNTHETIC),
        (f"run --db-password={SYNTHETIC} --verbose", SYNTHETIC),
        (f"java -Dpassword={SYNTHETIC} -jar app.jar", SYNTHETIC),
        (f"java -Ddb.password={SYNTHETIC}", SYNTHETIC),
        (f"redis://:{SYNTHETIC}@cache:6379/0", SYNTHETIC),
        (f"postgres://app:ab/{SYNTHETIC}@db/x", SYNTHETIC),
        (f"postgres://app:ab@{SYNTHETIC}@db/x", SYNTHETIC),
        (f"postgres://app:ab?{SYNTHETIC}#z@db/x", SYNTHETIC),
        (f"password=ab,{SYNTHETIC}", SYNTHETIC),
        (f"password=ab;{SYNTHETIC} user=ann", SYNTHETIC),
        (f"token=ab,cd;{SYNTHETIC}==", SYNTHETIC),
        (f"sending Basic {BASIC_TOKEN}", BASIC_TOKEN),
        ('body="{\\"password\\": \\"' + SYNTHETIC + '\\"}"', SYNTHETIC),
        ('payload {\\"user\\":\\"ann\\",\\"api_key\\":\\"' + SYNTHETIC + '\\"}', SYNTHETIC),
        ('{\\"password\\": \\"ab\\\\\\"' + SYNTHETIC + '\\"}', SYNTHETIC),
        ('{\\"password\\": \\"' + SYNTHETIC, SYNTHETIC),
        (f"MYSQL_PWD={SYNTHETIC}", SYNTHETIC),
        (f"db_pwd: {SYNTHETIC}", SYNTHETIC),
        (f"DB_PASS={SYNTHETIC}", SYNTHETIC),
        (f"dbPass={SYNTHETIC} smtp_pass={SYNTHETIC}", SYNTHETIC),
        (f"using {SK_KEY}", SK_KEY),
        (f"auth failed: password={SYNTHETIC}", SYNTHETIC),
        (f"error: token={SYNTHETIC}", SYNTHETIC),
        (f"JAVA_OPTS=-Dpassword={SYNTHETIC}", SYNTHETIC),
        (f"url=/login?password={SYNTHETIC}", SYNTHETIC),
    ],
)
def test_previously_leaked_shapes_are_masked(text, secret):
    redacted, counts = redact_text(text)

    assert secret not in redacted
    assert sum(counts.values()) >= 1
    assert redact_text(redacted) == (redacted, Counter())

    record = parse_one(f"2024-06-01T10:42:11Z INFO {text}")
    assert secret not in record.message + record.raw + json.dumps(record.attributes)


def test_masking_a_secret_keeps_the_pairs_around_it():
    redacted, _ = redact_text("Server=db;Password=ab,cd;Database=shop")
    assert redacted == "Server=db;Password=[REDACTED:key_value];Database=shop"


@pytest.mark.parametrize(
    "text",
    [
        "Basic configuration loaded",
        "using Basic authentication for user ann",
        "tests: first_pass=12 second_pass: 3 bypass=true",
        "GET http://shop:8080/users/ann@example.com 200",
        "max_tokens=500, prompt_tokens: 12; tokens_used=7",
        "task-scheduler-worker-node-01-primary-east started",
        'body="{\\"user\\": \\"ann\\", \\"max_tokens\\": 20}"',
    ],
)
def test_text_that_only_looks_secret_is_left_alone(text):
    assert redact_text(text) == (text, Counter())


def test_secrets_used_as_json_keys_are_masked_without_overwriting_fields():
    other = "gh" + "p_" + "B" * 36
    redacted, counts = redact_value({
        "seen": {GITHUB_TOKEN: 1, other: 2, "[REDACTED:provider_token]": 3, "plain": 4},
    })

    assert redacted == {"seen": {
        "[REDACTED:provider_token]": 1,
        "[REDACTED:provider_token]#2": 2,
        "[REDACTED:provider_token]#3": 3,
        "plain": 4,
    }}
    assert counts["provider_token"] == 2

    record = parse_one(json.dumps({"msg": "x", GITHUB_TOKEN: 1}))
    assert GITHUB_TOKEN not in record.raw + json.dumps(record.attributes)


# Levels and timestamps that used to raise

@pytest.mark.parametrize("value", ["9999-12-31T23:59:59-23:00", "0001-01-01T00:00:00+23:00"])
def test_timestamps_that_overflow_in_utc_are_rejected(value):
    assert parse_timestamp(value, NOW) == (None, False)
    for line in (json.dumps({"ts": value, "msg": "x"}), f"{value} INFO x"):
        assert "timestamp_invalid" in parse_one(line).flags


@pytest.mark.parametrize("raw", ["\u00b2", "\u2460", "\u0663", "9" * 50])
def test_unicode_and_huge_numeric_levels_are_unknown(raw):
    assert normalize_level(raw, "python")[0] == UNKNOWN
    assert parse_one(json.dumps({"level": raw, "msg": "x"})).level == UNKNOWN


def test_original_level_cap_applies_to_numbers_too():
    assert len(normalize_level(1e300)[1]) == 32
    assert len(normalize_level(10**100)[1]) == 32


def test_huge_access_log_byte_count_does_not_raise():
    line = '10.0.0.5 - - [01/Jun/2024:10:42:11 +0000] "GET / HTTP/1.1" 200 ' + "9" * 5000
    assert parse_one(line).format == "access"


@pytest.mark.parametrize(
    "event, expected",
    [
        ({"level": 30}, "INFO"), ({"level": 40}, "WARN"), ({"level": 50}, "ERROR"),
        ({"levelno": 30}, "WARN"), ({"levelno": 40}, "ERROR"), ({"levelno": 50}, "FATAL"),
        ({"levelname": "WARNING", "levelno": 30}, "WARN"),
    ],
)
def test_level_numbers_follow_pino_and_levelno_follows_python(event, expected):
    assert parse_one(json.dumps(event | {"msg": "x"})).level == expected


# Oversized physical lines

def test_oversized_line_is_recorded_and_none_of_it_is_kept():
    long_line = f"2024-06-01T10:00:00Z ERROR password={SYNTHETIC} " + "x" * MAX_LINE_CHARS
    stats = Counter()

    first, omitted, last = parse(
        f"2024-06-01T10:00:00Z INFO a\n{long_line}\n2024-06-01T10:00:01Z INFO b",
        default_service="cart", stats=stats,
    )

    assert (first.message, last.message) == ("a", "b")
    assert omitted.line_number == 2
    assert omitted.parse_status == "oversized_line"
    assert omitted.flags == {"oversized_line", "service_default"}
    assert omitted.message == omitted.raw == f"[OMITTED: line of {len(long_line)} characters exceeds {MAX_LINE_CHARS}]"
    assert stats["oversized_lines"] == 1
    assert stats["physical_lines"] == 3


def test_line_at_the_limit_is_still_parsed():
    line = "2024-06-01T10:00:00Z INFO " + "x" * MAX_LINE_CHARS
    record = parse_one(line[:MAX_LINE_CHARS])
    assert record.parse_status == "parsed"


def test_key_block_opened_on_an_oversized_line_stays_masked():
    opening = "x" * MAX_LINE_CHARS + " " + PEM_BEGIN
    records_ = parse("\n".join([opening, *PEM_BODY, PEM_END, "2024-06-01T10:00:01Z INFO next"]))

    everything = "".join(r.raw + r.message for r in records_)
    assert not any(body in everything for body in PEM_BODY)
    assert [r.parse_status for r in records_] == ["oversized_line", "unparsed", "parsed"]


def test_value_after_an_oversized_line_ending_in_a_key_is_masked():
    opening = "x" * MAX_LINE_CHARS + " password:"
    omitted, value = parse(f"{opening}\n{SYNTHETIC}")

    assert value.message == "[REDACTED:key_value]"
    assert value.redactions == Counter({"key_value": 1})


def test_value_pushed_into_an_overflow_record_is_still_masked():
    frames = "    frame\n" * (MAX_RECORD_LINES - 2)
    parsed = parse(f"2024-06-01T10:00:00Z ERROR x\n{frames}    password:\n    {SYNTHETIC}")

    assert SYNTHETIC not in "".join(r.raw + r.message for r in parsed)
    assert parsed[-1].parse_status == "continuation_overflow"


# Performance, end to end through parse_lines

HOSTILE_SHAPES = {
    "plain": lambda n: "a" * n,
    "dotted": lambda n: "a." * (n // 2),
    "url-scheme": lambda n: "a://" * (n // 4),
    "url-at": lambda n: "http://u:" + "@" * n,
    "jwt": lambda n: "eyJ-" * (n // 4),
    "dangling-key": lambda n: "password:" + " " * n + "x y",
    "auth-spaces": lambda n: "Authorization:" + " " * n + "[REDACTED:x]",
    "cookie-spaces": lambda n: "Cookie:" + " " * n + "[REDACTED:x]",
    "bearer-spaces": lambda n: "bearer " + " " * n,
    "basic-repeat": lambda n: "basic " * (n // 6),
    "keys": lambda n: "a:" * (n // 2),
    "sensitive-keys": lambda n: "password=" * (n // 9),
    "value-tail": lambda n: "password=" + "a," * (n // 2),
    "tail-key": lambda n: "password=a," + "b" * n,
    "quotes": lambda n: 'a="' * (n // 3),
    "escaped": lambda n: 'password\\":\\"' * (n // 12),
    "backslashes": lambda n: "password" + "\\" * n,
    "dashes": lambda n: "-" * n,
    "pem-begin": lambda n: "-----BEGIN " * (n // 11),
    "exception": lambda n: "Error" * (n // 5) + "!",
    "logfmt-quotes": lambda n: 'msg="' + "\\" * n,
    "digits": lambda n: "1" * n,
    "json-keys": lambda n: json.dumps({f"ghp_{'A' * 30}{i:05d}": 1 for i in range(n // 45)}),
}


@pytest.mark.parametrize("shape", HOSTILE_SHAPES)
@pytest.mark.parametrize("size", [8_000, 32_000, MAX_LINE_CHARS - 100, 1_000_000])
def test_parse_lines_stays_fast_on_hostile_input(shape, size):
    line = HOSTILE_SHAPES[shape](size)

    started = time.perf_counter()
    parsed = list(parse_lines([line, "    continuation", line], now=NOW))
    elapsed = time.perf_counter() - started

    # Quadratic matching takes many seconds at these sizes; the margin is for slow machines.
    assert elapsed < 2.0
    assert parsed
    if len(line) > MAX_LINE_CHARS:
        assert [r.parse_status for r in parsed].count("oversized_line") == 2


def test_nul_never_reaches_a_stored_field():
    """PostgreSQL text columns reject NUL, including inside JSON-decoded values."""
    (record,) = parse_lines(['{"level":"info","msg":"a\\u0000b","svc":"x\\u0000y"}'])

    assert "\x00" not in record.message and "\x00" not in record.raw
    assert "\x00" not in json.dumps(record.attributes, ensure_ascii=False)
