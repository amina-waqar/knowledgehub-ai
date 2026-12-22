"""
Turns raw log lines into normalised, redacted records.

Everything here is pure: no database, no FastAPI, no file I/O. Ingestion feeds
lines in and stores what comes out, so every rule about levels, timestamps,
multi-line records and secrets lives in this one module.

Order of work for each record:
    group lines into a bounded record -> redact -> parse fields -> truncate

A physical line longer than MAX_LINE_CHARS is not parsed at all. It becomes a
record of its own with parse_status "oversized_line" and a marker in place of
its content: cutting it first could split a secret into a piece that no longer
looks like one.

JSON lines are decoded first (in memory only) and then redacted value by
value, so the stored raw line is still valid JSON. Every other format is
redacted as text before its fields are parsed. Truncation always comes last,
so a secret is never cut in half and partly stored.

Redaction is pattern-based. It removes the common shapes of secrets; it does
not guarantee that a log is free of them. Known gaps:
  - secrets written in prose or passed as a separate word
    (`the password is x`, `--password x`)
  - key names not on the sensitive list
  - arrays or objects under a sensitive key in free text (JSON lines are fine)
  - an unquoted value containing a space, `&`, `}`, `]`, `)` or a quote, or a
    `,` or `;` followed by something that reads as another `key=value` pair
  - a URL password that is digits followed by `/`, `?` or `#` (reads as a port)
  - a private key logged with a timestamp on every line: only the first line
    of the block is recognised
  - JSON escaped inside a string is only searched for `"key": value` pairs

Every pattern must run in linear time: these functions see untrusted input.
"""
import base64
import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Iterator, Optional

MAX_RECORD_LINES = 200
MAX_RECORD_CHARS = 64_000
MAX_LINE_CHARS = MAX_RECORD_CHARS
MAX_ENTRY_CHARS = 16_000
MAX_ORIGINAL_LEVEL_CHARS = 32
MAX_REDACTION_DEPTH = 32

UNKNOWN = "UNKNOWN"
LEVELS = ("DEBUG", "INFO", "WARN", "ERROR", "FATAL", UNKNOWN)

EARLIEST_TIMESTAMP = datetime(2000, 1, 1, tzinfo=timezone.utc)


# Severity

LEVEL_WORDS = {
    **dict.fromkeys(["trace", "debug", "dbg", "fine", "finer", "finest", "verbose"], "DEBUG"),
    **dict.fromkeys(["info", "information", "informational", "notice"], "INFO"),
    **dict.fromkeys(["warn", "warning"], "WARN"),
    **dict.fromkeys(["error", "err", "severe"], "ERROR"),
    **dict.fromkeys(["fatal", "critical", "crit", "alert", "emerg", "emergency", "panic"], "FATAL"),
}

# A number only means something once we know which convention produced it.
NUMERIC_LEVELS = {
    "python": {10: "DEBUG", 20: "INFO", 30: "WARN", 40: "ERROR", 50: "FATAL"},
    "pino": {10: "DEBUG", 20: "DEBUG", 30: "INFO", 40: "WARN", 50: "ERROR", 60: "FATAL"},
    "syslog": {0: "FATAL", 1: "FATAL", 2: "FATAL", 3: "ERROR", 4: "WARN", 5: "INFO", 6: "INFO", 7: "DEBUG"},
}


def normalize_level(raw: Any, scale: Optional[str] = None) -> tuple[str, Optional[str]]:
    """
    Map a level as written to one of LEVELS.

    Returns (level, original). `original` is the value as written (trimmed,
    at most 32 chars), or None when there was no level at all. Anything not
    recognised is UNKNOWN, but its original spelling is kept.
    """
    if raw is None or isinstance(raw, bool):
        return UNKNOWN, None

    if isinstance(raw, (int, float)):
        if isinstance(raw, float) and not raw.is_integer():
            return UNKNOWN, str(raw)[:MAX_ORIGINAL_LEVEL_CHARS]
        number = int(raw)
        original = str(number)[:MAX_ORIGINAL_LEVEL_CHARS]
    else:
        original = str(raw).strip()[:MAX_ORIGINAL_LEVEL_CHARS]
        token = original.strip("[]():").strip().lower()
        if not token:
            return UNKNOWN, None
        if token in LEVEL_WORDS:
            return LEVEL_WORDS[token], original
        # Not str.isdigit(): that also accepts characters int() rejects, like "\u00b2".
        if not re.fullmatch(r"[0-9]{1,9}", token):
            return UNKNOWN, original
        number = int(token)

    if scale in NUMERIC_LEVELS:
        return NUMERIC_LEVELS[scale].get(number, UNKNOWN), original
    return UNKNOWN, original


# Timestamps

ISO_TIMESTAMP = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:[.,](\d{1,9}))?\s?(Z|z|[+-]\d{2}:?\d{2})?"
)
ACCESS_TIMESTAMP = re.compile(r"(\d{2})/([A-Za-z]{3})/(\d{4}):(\d{2}):(\d{2}):(\d{2}) ([+-]\d{4})")
MONTHS = {
    name: number
    for number, name in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1
    )
}


def _zone(text: str) -> timezone:
    if text in ("Z", "z"):
        return timezone.utc
    digits = text[1:].replace(":", "")
    offset = timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
    return timezone(-offset if text[0] == "-" else offset)


def _from_epoch(value: float) -> datetime:
    if value > 1e11:  # milliseconds
        value /= 1000
    return datetime.fromtimestamp(value, tz=timezone.utc)


def parse_timestamp(value: Any, now: Optional[datetime] = None) -> tuple[Optional[datetime], bool]:
    """
    Parse a timestamp to an aware UTC datetime.

    Returns (timestamp, assumed_utc). assumed_utc is True when the input had
    no zone and was treated as UTC. Unparsable or implausible values (before
    2000, or more than a day in the future) give (None, False).
    """
    now = now or datetime.now(timezone.utc)
    assumed_utc = False

    try:
        if value is None or isinstance(value, bool):
            return None, False
        if isinstance(value, (int, float)):
            parsed = _from_epoch(float(value))
        else:
            text = str(value).strip()
            if re.fullmatch(r"\d{10}(?:\.\d+)?|\d{13}", text):
                parsed = _from_epoch(float(text))
            elif match := ISO_TIMESTAMP.fullmatch(text):
                year, month, day, hour, minute, second, fraction, zone = match.groups()
                microsecond = int((fraction or "0")[:6].ljust(6, "0"))
                assumed_utc = zone is None
                parsed = datetime(
                    int(year), int(month), int(day), int(hour), int(minute), int(second),
                    microsecond, tzinfo=_zone(zone) if zone else timezone.utc,
                )
            elif match := ACCESS_TIMESTAMP.fullmatch(text):
                day, month_name, year, hour, minute, second, zone = match.groups()
                month = MONTHS.get(month_name.lower())
                if month is None:
                    return None, False
                parsed = datetime(
                    int(year), month, int(day), int(hour), int(minute), int(second), tzinfo=_zone(zone)
                )
            else:
                return None, False
        # Also inside the try: shifting a year 9999 value to UTC can overflow.
        parsed = parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None, False

    if not EARLIEST_TIMESTAMP <= parsed <= now + timedelta(days=1):
        return None, False
    return parsed, assumed_utc


# Redaction

SENSITIVE_KEYS = {
    "password", "passwd", "pwd", "passphrase", "secret", "token", "apikey", "xapikey",
    "authorization", "proxyauthorization", "cookie", "setcookie", "sessionid", "session",
    "privatekey", "credentials", "credential", "clientsecret", "accesstoken", "refreshtoken",
    "idtoken", "signature", "otp", "ssn", "dbpass",
}
SENSITIVE_KEY_SUFFIXES = ("password", "pwd", "secret", "token", "apikey", "privatekey", "accesskey", "secretkey")
PLURAL_KEY_SUFFIXES = tuple(suffix + "s" for suffix in SENSITIVE_KEY_SUFFIXES) + ("cookies", "sessions")


def _key_name(key: Any) -> str:
    return re.sub(r"[-_.\s]", "", str(key).lower())


# `pass` means a password after a prefix like DB_PASS. On its own, or in names
# like `first_pass`, it is usually a test result or a processing stage.
PASS_PREFIXES = {
    "admin", "database", "db", "ftp", "ldap", "mail", "mongo", "mq", "mysql", "pg", "postgres",
    "proxy", "rabbitmq", "redis", "root", "smtp", "sql", "ssh", "user",
}


def _is_pass_key(key: str) -> bool:
    words = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+", key)
    if len(words) < 2 or words[-1].lower() != "pass":
        return False
    return words[-2].lower() in PASS_PREFIXES or key.isupper()


def is_sensitive_key(key: Any) -> bool:
    """True for keys that can hold secrets, like `password`, `X-Api-Key` or `api_tokens`."""
    name = _key_name(key)
    return (
        name in SENSITIVE_KEYS
        or name.endswith(SENSITIVE_KEY_SUFFIXES + PLURAL_KEY_SUFFIXES)
        or _is_pass_key(str(key))
    )


# Metrics that end like a sensitive key but only ever hold counts (mostly LLM
# usage fields). Listed by name so nothing else slips through by accident.
HARMLESS_KEYS = {
    "maxtokens", "prompttokens", "completiontokens", "totaltokens", "inputtokens",
    "outputtokens", "cachedtokens", "reasoningtokens", "maxoutputtokens", "maxcompletiontokens",
    "maxnewtokens", "numtokens",
}


def should_mask(key: Any) -> bool:
    """
    Whether the value stored under `key` must be masked.

    Sensitive keys, singular or plural, are masked whatever the value's type.
    Only the named metrics in HARMLESS_KEYS are let through.
    """
    return is_sensitive_key(key) and _key_name(key) not in HARMLESS_KEYS


def _mask(kind: str) -> str:
    return f"[REDACTED:{kind}]"


PEM_BEGIN = re.compile(r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----")
PEM_END = re.compile(r"-----END [A-Z ]{0,40}PRIVATE KEY-----")
# With no END marker the block runs to the end of the text: fail safe.
PRIVATE_KEY_BLOCK = re.compile(
    r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----(?:.*?-----END [A-Z ]{0,40}PRIVATE KEY-----|.*)",
    re.DOTALL,
)
PEM_TAIL = re.compile(r".*?-----END [A-Z ]{0,40}PRIVATE KEY-----", re.DOTALL)

# Each pattern keeps its label (group "keep") and masks what follows. The
# possessive quantifiers (++, *+, ?+) stop long runs of spaces being re-scanned.
HEADER_PATTERNS = [
    ("auth_header", re.compile(
        r"(?i)(?P<keep>\b(?:proxy-)?authorization[\"']?+\s*+[:=]\s*+[\"']?+)"
        r"(?!\s*+\[REDACTED:)[^\r\n\"',;}]+"
    )),
    ("auth_header", re.compile(r"(?i)(?P<keep>\bbearer\s+)[A-Za-z0-9._~+/=-]{8,}")),
    ("cookie", re.compile(r"(?i)(?P<keep>\b(?:set-)?cookie\s*+:\s*+)(?!\[REDACTED:)[^\r\n]+")),
]
TOKEN_PATTERNS = [
    ("provider_token", re.compile(
        r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|xox[abposr]-[A-Za-z0-9-]{10,}"
        r"|AIza[\w-]{35}|[sr]k_(?:live|test)_[A-Za-z0-9]{10,}"
        r"|sk-(?:ant|proj|svcacct|admin)-[\w-]{16,}|sk-[A-Za-z0-9]{32,})"
    )),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
]
BASIC_AUTH = re.compile(r"(?i)(?P<keep>\bbasic[ \t]++)(?P<token>[A-Za-z0-9+/]{8,}+={0,2}+)")

# Where the address part of a URL stops: space, or a quote that closes a string.
URL_END = re.compile(r"[\s<>]|[\"'](?=[\s,;:}\])]|$)")
PORT_THEN_PATH = re.compile(r"[0-9]{1,5}(?:[/?#]|$)")

# Runs of the characters a JWT is made of. Matching whole runs keeps it linear.
TOKEN_RUN = re.compile(r"[\w.-]++")
JWT_START = re.compile(r"\beyJ(?=[\w-])")

# A `key=` or `key:` pair, up to where its value starts. Leading dashes and dots
# cover `--password=x`. Whether the value is masked depends on the key.
KEY_SEPARATOR = re.compile(
    r"(?<![\w.-])[.-]{0,4}+(?P<key>[A-Za-z_][\w.-]{0,127})[\"']?+\s*+[:=]\s*+"
)
# A quoted value without a closing quote runs to the end of the line.
PAIR_VALUE = re.compile(r"\"(?:[^\"\\\n]|\\.)*+\"?+|'[^'\n]*+'?+|[^\s\"'&,;}\])]++")
# A secret may contain `,` or `;`: keep masking unless what follows reads as the next pair.
VALUE_TAIL = re.compile(
    r"(?:[,;]++(?![.-]{0,4}+[A-Za-z_][\w.-]{0,127}+\s*+[:=]\s*+[^=\s,;])[^\s\"'&,;}\])]++)*+"
)
# `\"password\": \"x\"`: JSON that was itself written out as a string.
ESCAPED_PAIR = re.compile(
    r"(?<![\w.-])(?P<key>[A-Za-z_][\w.-]{0,127})\\{1,8}+[\"']\s*+[:=]\s*+(?P<open>\\{1,8}+[\"'])?+"
)
ESCAPED_SCALAR = re.compile(r"[^\s,}\]\\\"']++")


def _is_basic_credential(token: str) -> bool:
    """True if `token` decodes to `user:password`, so "Basic configuration" is left alone."""
    bare = token.rstrip("=")
    try:
        decoded = base64.b64decode(bare + "=" * (-len(bare) % 4), validate=True).decode("utf-8")
    except ValueError:
        return False
    return ":" in decoded and decoded.isprintable()


def _mask_url_credentials(text: str, counts: Counter) -> str:
    """
    Mask the password in `scheme://user:password@host`, including an empty user
    and passwords containing `/` or `@`. Each part between two "://" is looked
    at once, so the cost is linear however many there are.
    """
    if "://" not in text:
        return text
    parts = text.split("://")
    for index in range(1, len(parts)):
        scheme_end = parts[index - 1][-1:]
        if not (scheme_end.isalnum() or scheme_end in ("+", ".", "-")):
            continue
        part = parts[index]
        stop = URL_END.search(part)
        run = part[: stop.start()] if stop else part
        at = run.rfind("@")
        colon = run.find(":")
        if at < 0 or not 0 <= colon < at:
            continue
        user, password = run[:colon], run[colon + 1:at]
        if not password or user.startswith("[") or any(char in user for char in "/?#"):
            continue
        if PORT_THEN_PATH.match(run, colon + 1) or re.fullmatch(r"\[REDACTED:\w+\]", password):
            continue
        counts["url_credentials"] += 1
        parts[index] = run[: colon + 1] + _mask("url_credentials") + part[at:]
    return "://".join(parts)


def _mask_jwts(text: str, counts: Counter) -> str:
    if "eyJ" not in text:
        return text

    def mask_run(match: re.Match) -> str:
        segments = match.group(0).split(".")
        result, index = [], 0
        while index < len(segments):
            start = None
            if index + 2 < len(segments) and segments[index + 1] and segments[index + 2]:
                start = JWT_START.search(segments[index])
            if start:
                counts["jwt"] += 1
                result.append(segments[index][: start.start()] + _mask("jwt"))
                index += 3
            else:
                result.append(segments[index])
                index += 1
        return ".".join(result)

    return TOKEN_RUN.sub(mask_run, text)


def _mask_escaped_pairs(text: str, counts: Counter) -> str:
    if "\\" not in text:
        return text
    pieces, done, position = [], 0, 0
    while match := ESCAPED_PAIR.search(text, position):
        position = start = match.end()
        if not should_mask(match["key"]) or text.startswith("[REDACTED:", start):
            continue
        opening = match["open"]
        if opening:
            # The same quote at the same escaping depth; deeper ones are part of the value.
            closing = re.compile(r"(?<!\\)" + re.escape(opening)).search(text, start)
            if closing:
                end = closing.start()
            else:
                line_end = text.find("\n", start)
                end = len(text) if line_end < 0 else line_end
        else:
            scalar = ESCAPED_SCALAR.match(text, start)
            end = scalar.end() if scalar else start
        if end > start:
            counts["key_value"] += 1
            pieces.append(text[done:start] + _mask("key_value"))
            done = position = end
    pieces.append(text[done:])
    return "".join(pieces)


def _mask_key_values(text: str, counts: Counter) -> str:
    """
    Mask the values of sensitive keys. Values of other keys are not consumed,
    so a pair inside one (`error: password=x`, `msg="token=x"`) is still found.
    """
    pieces, done, position = [], 0, 0
    while match := KEY_SEPARATOR.search(text, position):
        position = start = match.end()
        if not should_mask(match["key"]):
            continue
        found = PAIR_VALUE.match(text, start)
        if not found:
            continue
        value, end = found.group(0), found.end()
        quote = value[0] if value[0] in "\"'" else ""
        inner = value[1:] if quote else value
        closing = quote if quote and inner.endswith(quote) else ""
        if closing:
            inner = inner[:-1]
        if not inner:
            continue
        if inner.startswith("[REDACTED:"):
            # Already masked by an earlier pattern; drop anything still stuck to it.
            if not quote and text.startswith("]", end):
                tail_end = VALUE_TAIL.match(text, end + 1).end()
                if tail_end > end + 1:
                    pieces.append(text[done: end + 1])
                    done = tail_end
                    end = tail_end
            position = end
            continue
        if not quote:
            end = VALUE_TAIL.match(text, end).end()
        counts["key_value"] += 1
        pieces.append(text[done:start] + f"{quote}{_mask('key_value')}{closing}")
        done = position = end
    pieces.append(text[done:])
    return "".join(pieces)


def redact_text(text: str) -> tuple[str, Counter]:
    """Mask secrets in free text. Returns the new text and a count per kind."""
    counts: Counter = Counter()

    def mask_block(match: re.Match) -> str:
        counts["private_key"] += 1
        return _mask("private_key")

    def mask_basic(match: re.Match) -> str:
        if not _is_basic_credential(match["token"]):
            return match.group(0)
        counts["auth_header"] += 1
        return match["keep"] + _mask("auth_header")

    def apply(patterns: list, value: str) -> str:
        for kind, pattern in patterns:
            def mask(match: re.Match, kind: str = kind) -> str:
                counts[kind] += 1
                return (match.groupdict().get("keep") or "") + _mask(kind)

            value = pattern.sub(mask, value)
        return value

    text = PRIVATE_KEY_BLOCK.sub(mask_block, text)
    text = apply(HEADER_PATTERNS, text)
    text = BASIC_AUTH.sub(mask_basic, text)
    text = _mask_url_credentials(text, counts)
    text = _mask_jwts(text, counts)
    text = apply(TOKEN_PATTERNS, text)
    text = _mask_escaped_pairs(text, counts)
    text = _mask_key_values(text, counts)
    return text, counts


def redact_value(value: Any, _depth: int = 0) -> tuple[Any, Counter]:
    """
    Mask secrets in decoded JSON (dicts, lists, strings, scalars) at any depth.

    A sensitive key masks its whole value, whatever its type: string, number,
    list or object. Only empty values (null, "", [], {}) are kept, since they
    hold nothing. Other strings go through redact_text. Structure is
    preserved, so the result is still valid JSON.

    Keys are redacted too. If two keys become the same text, later ones get a
    "#2" suffix, so no field overwrites another.
    """
    counts: Counter = Counter()
    if _depth > MAX_REDACTION_DEPTH:
        return "[TRUNCATED:depth]", counts

    if isinstance(value, dict):
        result = {}
        suffixes: dict[str, int] = {}
        for key, item in value.items():
            key = _valid_text(key)
            safe_key, key_counts = redact_text(key)
            counts.update(key_counts)
            name = safe_key
            while name in result:
                suffixes[safe_key] = suffixes.get(safe_key, 1) + 1
                name = f"{safe_key}#{suffixes[safe_key]}"
            if should_mask(key) and item not in (None, "", [], {}):
                if isinstance(item, str) and re.fullmatch(r"\[REDACTED:\w+\]", item):
                    result[name] = item
                else:
                    counts["key_value"] += 1
                    result[name] = _mask("key_value")
            else:
                result[name], nested = redact_value(item, _depth + 1)
                counts.update(nested)
        return result, counts

    if isinstance(value, list):
        items = []
        for item in value:
            redacted, nested = redact_value(item, _depth + 1)
            items.append(redacted)
            counts.update(nested)
        return items, counts

    if isinstance(value, str):
        return redact_text(_valid_text(value))

    return value, counts


def _valid_text(text: str) -> str:
    # JSON can encode lone surrogates ("\ud800") that UTF-8 cannot store, and
    # NUL ("\u0000"), which Postgres text columns reject.
    return text.encode("utf-8", "replace").decode("utf-8").replace("\x00", "\ufffd")


def _redact_pem_tail(text: str) -> str:
    """Mask the start of a record that begins inside a key block split by the size bound."""
    match = PEM_TAIL.match(text)
    if match:
        return _mask("private_key") + text[match.end():]
    return _mask("private_key")


# Grouping lines into records

# A line shaped like a log record starts a new record even when indented.
RECORD_START = re.compile(
    r"\s*(?:\{|\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}|\S+ \S+ \S+ \[\d{2}/[A-Za-z]{3}/\d{4}:"
    r"|(?:ts|time|timestamp|level|lvl)=\S)"
)
# The key a line ends on, as in `password:` with the value still to come.
TRAILING_KEY = re.compile(r"[A-Za-z_][\w.-]*$")
TRACEBACK_START = re.compile(
    r"Traceback \(most recent call last\):|Caused by:|During handling of the above exception"
    r"|The above exception was the direct cause"
)
FRAMES_OMITTED = re.compile(r"\.\.\. \d+ (?:more|common frames omitted)")
# Inside a traceback, the line naming the exception ends it: `KeyError: 'x'`,
# `requests.exceptions.ReadTimeout: ...`, or a bare `StopIteration`.
TRACEBACK_END = re.compile(r"[A-Za-z_][\w.$]*(?::(?:\s|$)|$)")
# Outside one, only an obvious exception name counts, and only if frames follow.
EXCEPTION_LINE = re.compile(r"[A-Za-z_][\w.$]*(?:Error|Exception|Exit|Interrupt|Warning)(?::|\s*$)")
FRAME_LINE = re.compile(r"\s+(?:at\s|File \")")


def is_continuation(line: str, in_traceback: bool = False, next_line: Optional[str] = None) -> bool:
    """
    True if `line` belongs to the record before it.

    Only recognisable stack-trace shapes count: indented lines, traceback
    headers, `Caused by:`, `... 5 more`, the exception line that ends a
    traceback, and an exception line followed by stack frames.
    """
    if line[:1] in (" ", "\t"):
        return True
    if TRACEBACK_START.match(line) or FRAMES_OMITTED.match(line):
        return True
    if in_traceback:
        return bool(TRACEBACK_END.match(line))
    return bool(EXCEPTION_LINE.match(line) and next_line and FRAME_LINE.match(next_line))


@dataclass
class RawRecord:
    line_number: int
    lines: list[str] = field(default_factory=list)
    overflow: bool = False
    pem_continuation: bool = False
    chars: int = 0
    # Set when a line was too long to parse; `lines` then holds only a marker.
    omitted_chars: int = 0
    # Lines replaced because they held the value of a key in an earlier record.
    masked_lines: int = 0

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def add(self, line: str) -> None:
        self.lines.append(line)
        self.chars += len(line) + 1

    def is_full_for(self, line: str) -> bool:
        return len(self.lines) >= MAX_RECORD_LINES or self.chars + len(line) + 1 > MAX_RECORD_CHARS


def _clean_line(line: str) -> str:
    # Postgres text columns cannot store NUL characters.
    return line.rstrip("\r\n").replace("\x00", "\ufffd")


def _dangling_secret_key(line: str) -> bool:
    """True if the line ends in `password:` or `"api_key": ` with no value yet."""
    tail = line.rstrip()
    if tail[-1:] in ('"', "'"):
        tail = tail[:-1].rstrip()
    if tail[-1:] not in (":", "="):
        return False
    tail = tail[:-1].rstrip().rstrip("\"'\\")
    match = TRAILING_KEY.search(tail[-130:])
    return bool(match) and should_mask(match.group(0))


def _pem_open(line: str, was_open: bool) -> bool:
    """Whether a private key block is still open after this line."""
    begin = max((match.start() for match in PEM_BEGIN.finditer(line)), default=-1)
    end = max((match.start() for match in PEM_END.finditer(line)), default=-1)
    if begin > end:
        return True
    return False if end >= 0 else was_open


def iter_records(lines: Iterable[str], stats: Optional[Counter] = None) -> Iterator[RawRecord]:
    """
    Group physical lines into records.

    A line joins the previous record only if it is a recognised continuation,
    sits inside an open private key block, or holds the value of a sensitive
    key left dangling at the end of the previous line (`password:` then the
    value). Every other line, malformed ones included, starts its own
    record. A line shaped like a log record always starts a new one, even
    when indented. A record holds at most
    MAX_RECORD_LINES lines and MAX_RECORD_CHARS characters; past that a new
    record marked `overflow` is started. A line longer than MAX_LINE_CHARS
    becomes a marker record of its own (see the module docstring). So no line
    is ever silently dropped. Blank lines are skipped and counted.
    """
    stats = stats if stats is not None else Counter()
    current: Optional[RawRecord] = None
    in_traceback = False
    in_pem = False
    awaiting_secret = False

    remaining = iter(lines)
    upcoming = next(remaining, None)
    number = 0

    while upcoming is not None:
        line = _clean_line(upcoming)
        upcoming = next(remaining, None)
        number += 1
        stats["physical_lines"] += 1

        if not line.strip():
            stats["blank_lines"] += 1
            continue

        starts_record = bool(RECORD_START.match(line))
        if starts_record:
            in_pem = False

        if len(line) > MAX_LINE_CHARS:
            # Nothing of the line is stored, but what it opens still affects the next ones.
            if current is not None:
                yield current
                current = None
            stats["oversized_lines"] += 1
            marker = f"[OMITTED: line of {len(line)} characters exceeds {MAX_LINE_CHARS}]"
            yield RawRecord(number, [marker], omitted_chars=len(line))
            in_pem = _pem_open(line, in_pem)
            awaiting_secret = _dangling_secret_key(line)
            in_traceback = False
            continue

        next_line = None
        if upcoming is not None and len(upcoming) <= MAX_LINE_CHARS:
            next_line = _clean_line(upcoming)
        joins = current is not None and not starts_record and (
            in_pem or awaiting_secret or PEM_BEGIN.match(line)
            or is_continuation(line, in_traceback, next_line)
        )
        overflows = joins and current.is_full_for(line)

        # The key is in an earlier record, so redaction would not see it: mask here.
        stored, masked = line, 0
        if awaiting_secret and not starts_record and (current is None or overflows) and not PEM_BEGIN.search(line):
            stored, masked = _mask("key_value"), 1
        awaiting_secret = _dangling_secret_key(line)

        if joins and not overflows:
            current.add(stored)
            stats["merged_lines"] += 1
        else:
            if current is not None:
                yield current
            if overflows:
                stats["overflow_records"] += 1
            current = RawRecord(number, overflow=bool(overflows), pem_continuation=in_pem, masked_lines=masked)
            current.add(stored)

        if TRACEBACK_START.match(line):
            in_traceback = True
        elif not (in_traceback and line[:1] in (" ", "\t")):
            in_traceback = False

        in_pem = _pem_open(line, in_pem)

    if current is not None:
        yield current


# Parsing one record

TIMESTAMP_KEYS = ("timestamp", "@timestamp", "time", "ts", "datetime")
# (key, numeric convention). A number in `level` follows Node's pino and bunyan
# (30 is INFO); a number in `levelno` follows Python's logging (30 is WARN).
# This refines the Stage 3 plan, which read `level` numbers as Python's.
# Python's JSON loggers write `levelname`, with the number in `levelno`.
LEVEL_KEYS = (
    ("level", "pino"), ("severity", "syslog"), ("levelname", None), ("levelno", "python"),
    ("lvl", None), ("log.level", None), ("syslog_severity", "syslog"),
)
MESSAGE_KEYS = ("message", "msg", "event")
SERVICE_KEYS = ("service.name", "service", "app", "logger", "component")

_LEVEL_ALTERNATION = "|".join(sorted(LEVEL_WORDS, key=len, reverse=True))
TEXT_LINE = re.compile(
    r"(?P<ts>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,9})?\s?(?:Z|z|[+-]\d{2}:?\d{2})?)\s+"
    r"(?:"
    r"-\s+(?P<logger>[\w.-]+)\s+-\s+(?P<pylevel>[A-Za-z]+)\s+-\s?"
    r"|(?:\[(?P<blevel>[A-Za-z]{1,16})\]|(?P<level>(?i:" + _LEVEL_ALTERNATION + r"))\b:?)\s*"
    r"(?:\[(?P<bservice>[\w.-]{1,100})\]\s*|(?P<dservice>[\w.-]{1,100})\s+-\s+)?"
    r")?"
    r"(?P<message>.*)"
)
ACCESS_LINE = re.compile(
    r"(?P<client_ip>\S+) \S+ \S+ \[(?P<ts>[^\]]{1,40})\] "
    r"\"(?P<method>[A-Z]{1,10}) (?P<path>\S+)(?: [^\"]{0,20})?\" (?P<status>\d{3}) (?P<bytes>\d{1,18}|-)"
    r"(?: \"[^\"]*\" \"(?P<user_agent>[^\"]*)\")?.*"
)
# The lookbehind and length bound stop a long word without "=" being re-scanned
# from every character.
LOGFMT_PAIR = re.compile(
    r"(?<![\w.-])[.-]{0,4}+([A-Za-z_][\w.-]{0,127})=(\"(?:[^\"\\]|\\.)*+\"?+|\S*+)"
)
SERVICE_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,99}")


@dataclass
class ParsedRecord:
    line_number: int
    line_count: int
    message: str
    raw: str
    level: str = UNKNOWN
    original_level: Optional[str] = None
    timestamp: Optional[datetime] = None
    service: Optional[str] = None
    attributes: Optional[dict] = None
    format: str = "unparsed"
    parse_status: str = "unparsed"
    flags: set[str] = field(default_factory=set)
    redactions: Counter = field(default_factory=Counter)


@dataclass
class _Fields:
    format: str
    message: str
    timestamp: Any = None
    level: Any = None
    level_scale: Optional[str] = None
    service: Any = None
    attributes: Optional[dict] = None
    level_inferred: bool = False
    json_data: Optional[dict] = None
    message_is_raw: bool = False


def clean_service(value: Any) -> Optional[str]:
    """Lowercase service id made of [a-z0-9._-], at most 100 chars; otherwise None."""
    if not isinstance(value, str):
        return None
    name = value.strip().lower()
    return name if SERVICE_NAME.fullmatch(name) else None


def _lookup(data: dict, key: str) -> tuple[bool, Any]:
    if key in data:
        return True, data[key]
    parent, _, child = key.partition(".")
    nested = data.get(parent) if child else None
    if isinstance(nested, dict) and child in nested:
        return True, nested[child]
    return False, None


def _remove(data: dict, key: str) -> None:
    if key in data:
        del data[key]
        return
    parent, _, child = key.partition(".")
    nested = {k: v for k, v in data[parent].items() if k != child}
    if nested:
        data[parent] = nested
    else:
        del data[parent]


def _take(data: dict, keys: Iterable[str], accept=lambda value: True) -> Any:
    for key in keys:
        found, value = _lookup(data, key)
        if found and accept(value):
            _remove(data, key)
            return value
    return None


def _is_scalar(value: Any) -> bool:
    return isinstance(value, (str, int, float)) and not isinstance(value, bool)


def _finite_float(text: str) -> Any:
    # 1e999 decodes to infinity, which json.dumps would write as invalid JSON.
    number = float(text)
    return number if math.isfinite(number) else text


def _parse_json(line: str) -> Optional[tuple[_Fields, Counter]]:
    """
    Decode one JSON object line. Returns None for anything else, including
    malformed, too deeply nested or oversized input, so the caller falls back
    to the text parsers instead of failing.
    """
    try:
        # NaN/Infinity and overflowing floats are kept as strings.
        data = json.loads(line, parse_constant=str, parse_float=_finite_float)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None

    data, counts = redact_value(data)
    redacted_event = json.loads(json.dumps(data))  # independent copy for `raw`

    timestamp = _take(data, TIMESTAMP_KEYS, _is_scalar)
    level, scale = None, None
    for key, key_scale in LEVEL_KEYS:
        found, value = _lookup(data, key)
        if found and _is_scalar(value):
            level, scale = value, key_scale
            _remove(data, key)
            break
    message = _take(data, MESSAGE_KEYS, lambda value: value is not None)
    service = _take(data, SERVICE_KEYS, lambda value: isinstance(value, str))

    fields = _Fields("json", "", timestamp, level, scale, service, data or None, json_data=redacted_event)
    if message is None:
        fields.message_is_raw = True
    elif isinstance(message, str):
        fields.message = message
    else:
        fields.message = json.dumps(message, ensure_ascii=False)
    return fields, counts


def _parse_access(line: str) -> Optional[_Fields]:
    match = ACCESS_LINE.fullmatch(line)
    if not match:
        return None
    status = int(match["status"])
    level = "error" if status >= 500 else "warn" if status >= 400 else "info"
    attributes = {
        "client_ip": match["client_ip"],
        "method": match["method"],
        "path": match["path"],
        "status": status,
        "bytes": None if match["bytes"] == "-" else int(match["bytes"]),
    }
    if match["user_agent"] is not None:
        attributes["user_agent"] = match["user_agent"]
    message = f"{match['method']} {match['path']} {status}"
    return _Fields("access", message, match["ts"], level, None, None, attributes, level_inferred=True)


def _parse_text(line: str) -> Optional[_Fields]:
    match = TEXT_LINE.fullmatch(line)
    if not match:
        return None
    level = match["pylevel"] or match["blevel"] or match["level"]
    service = match["logger"] or match["bservice"] or match["dservice"]
    return _Fields("text", match["message"], match["ts"], level, None, service)


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return value


def _parse_logfmt(line: str) -> Optional[_Fields]:
    pairs = {key: _unquote(value) for key, value in LOGFMT_PAIR.findall(line)}
    known = {*TIMESTAMP_KEYS, *MESSAGE_KEYS, *(key for key, _ in LEVEL_KEYS)}
    if len(pairs) < 2 or not known & pairs.keys():
        return None

    timestamp = _take(pairs, TIMESTAMP_KEYS)
    level = next((pairs.pop(key) for key, _ in LEVEL_KEYS if key in pairs), None)
    message = _take(pairs, MESSAGE_KEYS) or ""
    service = _take(pairs, SERVICE_KEYS)
    return _Fields("logfmt", message, timestamp, level, None, service, pairs or None)


TRUNCATED_MARKER = " [TRUNCATED]"


def _truncate(text: str, limit: int = MAX_ENTRY_CHARS) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[: limit - len(TRUNCATED_MARKER)] + TRUNCATED_MARKER, True


def _shorten_strings(value: Any, cap: int) -> Any:
    if isinstance(value, dict):
        return {key: _shorten_strings(item, cap) for key, item in value.items()}
    if isinstance(value, list):
        return [_shorten_strings(item, cap) for item in value]
    if isinstance(value, str) and len(value) > cap:
        return value[:cap] + TRUNCATED_MARKER
    return value


def fit_json(data: Any, limit: int = MAX_ENTRY_CHARS) -> tuple[str, bool]:
    """
    Serialise `data` to at most `limit` characters and still valid JSON.

    Long strings are shortened step by step. If that is not enough (very
    many keys, say), the result is `{"_truncated": true}`. The input is
    already redacted, so shortening can never expose part of a secret.
    """
    text = json.dumps(data, ensure_ascii=False)
    if len(text) <= limit:
        return text, False
    cap = 4096
    while cap >= 16:
        text = json.dumps(_shorten_strings(data, cap), ensure_ascii=False)
        if len(text) <= limit:
            return text, True
        cap //= 4
    return json.dumps({"_truncated": True}), True


def parse_record(
    record: RawRecord,
    default_service: Optional[str] = None,
    now: Optional[datetime] = None,
) -> ParsedRecord:
    """Redact, parse and truncate one grouped record."""
    if record.omitted_chars:
        service = clean_service(default_service)
        return ParsedRecord(
            line_number=record.line_number,
            line_count=len(record.lines),
            message=record.text,
            raw=record.text,
            parse_status="oversized_line",
            service=service,
            flags={"oversized_line", "service_default"} if service else {"oversized_line"},
        )

    text = record.text
    redactions: Counter = Counter()
    if record.masked_lines:
        redactions["key_value"] += record.masked_lines
    if record.pem_continuation:
        text = _redact_pem_tail(text)
        redactions["private_key"] += 1

    first, _, rest = text.partition("\n")
    json_result = _parse_json(first) if first.lstrip().startswith("{") else None
    truncated = False

    if json_result:
        fields, counts = json_result
        redactions.update(counts)
        if rest:
            rest, counts = redact_text(rest)
            redactions.update(counts)
        # Keep the JSON part valid; any continuation text gets what space is left.
        raw, truncated = fit_json(fields.json_data, MAX_ENTRY_CHARS // 2 if rest else MAX_ENTRY_CHARS)
        if rest:
            rest, rest_cut = _truncate(rest, MAX_ENTRY_CHARS - len(raw) - 1)
            truncated = truncated or rest_cut
            raw = f"{raw}\n{rest}"
        message = raw if fields.message_is_raw else fields.message
    else:
        text, counts = redact_text(text)
        redactions.update(counts)
        raw = text
        first, _, rest = text.partition("\n")
        line = first.strip()
        fields = _parse_access(line) or _parse_text(line) or _parse_logfmt(line) or _Fields("unparsed", first)
        if fields.attributes:
            fields.attributes, counts = redact_value(fields.attributes)
            redactions.update(counts)
        message = fields.message

    if rest and not (json_result and fields.message_is_raw):
        message = f"{message}\n{rest}"

    result = ParsedRecord(
        line_number=record.line_number,
        line_count=len(record.lines),
        message=message,
        raw=raw,
        format=fields.format,
        attributes=fields.attributes,
        redactions=redactions,
    )
    if truncated:
        result.flags.add("truncated")

    if fields.format != "unparsed":
        result.parse_status = "parsed"
        result.level, result.original_level = normalize_level(fields.level, fields.level_scale)
        if fields.level_inferred:
            # Derived from the HTTP status, so there is no level as written.
            result.original_level = None
            result.flags.add("level_inferred")
        if fields.timestamp is None:
            result.flags.add("timestamp_missing")
        else:
            result.timestamp, assumed_utc = parse_timestamp(fields.timestamp, now)
            if result.timestamp is None:
                result.flags.add("timestamp_invalid")
            elif assumed_utc:
                result.flags.add("timestamp_assumed_utc")

    if record.overflow:
        result.parse_status = "continuation_overflow"
    if len(record.lines) > 1:
        result.flags.add("multiline")

    result.service = clean_service(fields.service)
    if result.service is None and clean_service(default_service):
        result.service = clean_service(default_service)
        result.flags.add("service_default")

    result.message, message_cut = _truncate(result.message)
    result.raw, raw_cut = _truncate(result.raw)
    if result.attributes:
        attributes_text, attributes_cut = fit_json(result.attributes)
        if attributes_cut:
            result.attributes = json.loads(attributes_text)
    else:
        attributes_cut = False
    if message_cut or raw_cut or attributes_cut:
        result.flags.add("truncated")

    return result


def parse_lines(
    lines: Iterable[str],
    default_service: Optional[str] = None,
    now: Optional[datetime] = None,
    stats: Optional[Counter] = None,
) -> Iterator[ParsedRecord]:
    """Group, redact and parse a stream of lines."""
    for record in iter_records(lines, stats):
        yield parse_record(record, default_service, now)
