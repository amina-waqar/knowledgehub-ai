"""
Message templates and correlation identifiers for log entries.

A *template* is a log message with the parts that vary from one occurrence to
the next replaced by placeholders, so "Redis timeout after 3000ms reading key
cart:5724" and "Redis timeout after 5000ms reading key cart:91" are the same
template, "Redis timeout after <DUR> reading key cart:<NUM>". Entries with the
same template form a cluster. The template is computed once, when a log is
ingested, from the stored (already redacted) message, and the cluster is simply
the entries that share its hash; there is no clustering state to keep in step.

What is masked and what is not matters more than the machinery. A rule that
masks too little splits one problem into many clusters; one that masks too much
merges different problems. So the rules keep what changes a message's meaning:

    kept:    HTTP status codes and other numbers that follow a word such as
             "status", "code", "returned", "errno" or "signal"; error codes such
             as ORA-00060 or SQLSTATE[40001]; exception and operation names; any
             ordinary word, including the words of a quoted value
    masked:  durations, sizes, percentages, versions, timestamps, IPv4
             addresses, UUIDs, hex identifiers, identifiers with a known prefix
             (ORD-123, user42), the values of id-like key=value pairs, path
             segments that contain digits, and the remaining bare numbers

The first line of a multi-line message gives the template; the exception type
named at the end of a stack trace is appended, because two traces that start the
same way and end in different exceptions are different problems.

Versioning. TEMPLATE_VERSION is part of every stored hash ("v1:" + 16 hex
characters). Any change to the rules that can change a template must change the
version. Rows of different versions never share a hash, so a mixed database shows
the old rows as a separate (stale) group instead of silently merging clusters
built by different rules; a backfill (scripts/backfill_log_templates.py) brings
old rows to the current version.

Collisions. The hash is the first 64 bits of SHA-256, so two templates in one
workspace colliding is about one in 10^7 at a million distinct templates. It
cannot be ruled out, so ingestion counts collisions it sees inside one file
(ingest_stats["templates"]["collisions"]). A collision between templates in
different files is not detected; its effect would be two kinds of message shown
as one, which the example message and the entries behind it would reveal. See
docs/investigation.md.
"""
import hashlib
import re
from typing import Optional

TEMPLATE_VERSION = 1
MAX_TEMPLATE_CHARS = 300
HASH_PREFIX = f"v{TEMPLATE_VERSION}:"
MAX_PROTECTED = 24

# A number that follows one of these words keeps its value.
_CUES = (
    r"status(?: code)?|code|http|returned|responded(?: with)?|response|errno|exit(?: code| status)?|"
    r"signal|sqlstate|error|err|failed with"
)
_CUE_NUMBER = re.compile(rf"(?i)\b(?P<cue>{_CUES})(?P<gap>[\s=:\[(]{{1,3}})(?P<num>\d{{1,5}})\b")
# Codes whose prefix is a known family keep their digits; every other
# PREFIX-123456 is an identifier (ORD-448155, SKU-1042).
_CODE_PREFIXES = "ORA|SQL|ERR|ERROR|HTTP|WSA|HY|PG|MY|DB|EX|AWS|AZ|GCP|CVE|RFC"
_ERROR_CODE = re.compile(rf"\b(?:{_CODE_PREFIXES})-?\d{{3,6}}\b|SQLSTATE\[\w+\]")
# A status code with no cue word is still a status code when it is bracketed, is
# followed by its reason phrase, or opens the line ("503 handler error").
_STATUS_CONTEXT = re.compile(
    r"[(\[](?P<a>[1-5]\d{2})[)\]]"
    r"|\b(?P<b>[1-5]\d{2})(?= (?:Bad Gateway|Not Found|Service Unavailable|Too Many Requests|Gateway Timeout|"
    r"Internal Server Error|Forbidden|Unauthorized|Conflict|Bad Request|OK|Created)\b)"
    r"|^(?P<c>4[0-5]\d|5[01]\d)(?= (?:error|handler|not found|bad|service|gateway|internal|forbidden|unauthori[sz]ed|"
    r"timeout|too many|conflict|returned|from|response)\b)"
)
# Context a line carries after its message ("... request_id=abc trace_id=def"). It
# says which request this was, not what happened, and some lines have it while
# others of the same kind do not.
_TRAILING_IDS = re.compile(r"(?:\s+[\w.-]*(?:_id|-id|Id|ID)=\S+)+\s*$")
_ACCESS = re.compile(r"^(?P<method>[A-Z]{3,7}) (?P<path>\S+) (?P<status>\d{3})$")

_UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_TIMESTAMP = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
_CLOCK = re.compile(r"\b\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\b")
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d{1,5})?\b")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_VERSION = re.compile(r"\b\d+(?:\.\d+){2,}\b")
_HEX_LITERAL = re.compile(r"\b0x[0-9a-fA-F]+\b")
_LONG_HEX = re.compile(r"\b[0-9a-f]{12,}\b")
_PREFIXED_HEX = re.compile(r"\b(?P<prefix>[A-Za-z]{2,6})-[0-9a-f]{8,}\b")
_DURATION = re.compile(
    r"\b\d+(?:\.\d+)?\s?(?:ms|msec|msecs|milliseconds?|us|µs|ns|s|sec|secs|seconds?|min|mins|minutes?|h|hrs?|hours?)\b"
)
_SIZE = re.compile(r"\b\d+(?:\.\d+)?\s?(?:B|KB|MB|GB|TB|KiB|MiB|GiB|bytes?)\b")
_PERCENT = re.compile(r"\b\d+(?:\.\d+)?%")
_ID_PREFIX = re.compile(r"\b(?P<prefix>[A-Za-z]{2,6})-(?P<digits>\d{3,})\b")
_NAMED_NUMBER = re.compile(
    r"\b(?P<word>user|usr|acct|account|cust|customer|client|worker|node|pod|host|srv|server|job|task|thread|"
    r"conn|connection|session|req|request|trace|txn|tx|order|ord|sku)[-_]?\d+\b",
    re.IGNORECASE,
)
_ID_PAIR = re.compile(
    r"\b(?P<key>\w*(?:id|uid|uuid|session|user|username|account|order|sku|job|pid|trace|request|req|host|hostname|pod|node|"
    r"client|ip|addr|address|email|charge)\w*)(?P<sep>\s*[=:]\s*)(?P<value>[^\s,;)\]}\"']+)",
    re.IGNORECASE,
)
_PREFIXED_NUMBER = re.compile(r"\b(?P<prefix>[A-Za-z_]{2,20}):\d+\b")
_QUOTED = re.compile(r"(?P<q>[\"'])(?P<body>[^\"'\n]{0,200})(?P=q)")
_PATH = re.compile(r"(?<![\w<>:])(?P<path>/[\w.~%+-]*(?:/[\w.~%+-]*)+)(?P<query>\?\S*)?")
_NUMBER = re.compile(r"(?<![\w<$#.])[-+]?\d+(?:\.\d+)?(?![\w>])")
_SPACES = re.compile(r"\s+")
_PROTECTED = re.compile("([a-z])")
# Exception types as they appear in stack traces and at the end of a message.
_EXCEPTION = re.compile(
    r"^\s*(?:Caused by:\s*|Exception in thread \S+\s*)?(?P<type>(?:[A-Za-z_][\w$]*\.)*[A-Z][\w$]*"
    r"(?:Error|Exception|Timeout|Failure|Exit|Interrupt|Fault|Panic))\b"
)


def _protect_segment(segment: str) -> str:
    if segment.isdigit() or _UUID.fullmatch(segment) or (len(segment) >= 4 and re.search(r"\d", segment) and not re.fullmatch(r"v\d+", segment, re.I)):
        return "<ID>"
    return segment


def _path(match: re.Match) -> str:
    segments = match["path"].split("/")
    cleaned = "/".join(_protect_segment(s) if s else s for s in segments)
    return cleaned + ("?<Q>" if match["query"] else "")


def _quoted(match: re.Match) -> str:
    body = match["body"]
    if re.search(r"[\d@/]", body) or len(body) > 40:
        return f'{match["q"]}<STR>{match["q"]}'
    return match[0]


def _id_pair(match: re.Match) -> str:
    value = match["value"]
    if value.startswith("[REDACTED") or value.startswith("<"):
        return match[0]
    return f'{match["key"]}{match["sep"]}<ID>'


def normalise_line(line: str) -> str:
    """The template of one line (no exception suffix, no length cap)."""
    line = _TRAILING_IDS.sub("", _SPACES.sub(" ", line).strip())
    access = _ACCESS.match(line)
    if access:
        path = _PATH.sub(_path, access["path"])
        return f'{access["method"]} {path} {access["status"]}'

    kept: list[str] = []

    def keep(text: str) -> str:
        if len(kept) >= MAX_PROTECTED:
            return text
        kept.append(text)
        return "" + chr(96 + len(kept)) + ""

    line = _CUE_NUMBER.sub(lambda m: m["cue"] + m["gap"] + keep(m["num"]), line)
    line = _ERROR_CODE.sub(lambda m: keep(m[0]), line)
    line = _STATUS_CONTEXT.sub(lambda m: m[0].replace(m["a"] or m["b"] or m["c"], keep(m["a"] or m["b"] or m["c"])), line)
    line = _QUOTED.sub(_quoted, line)
    line = _PATH.sub(_path, line)
    line = _UUID.sub("<UUID>", line)
    line = _TIMESTAMP.sub("<TS>", line)
    line = _CLOCK.sub("<TIME>", line)
    line = _DATE.sub("<DATE>", line)
    line = _IPV4.sub("<IP>", line)
    line = _EMAIL.sub("<EMAIL>", line)
    line = _VERSION.sub("<VER>", line)
    line = _HEX_LITERAL.sub("<HEX>", line)
    line = _PREFIXED_HEX.sub(lambda m: m["prefix"] + "-<ID>", line)
    line = _LONG_HEX.sub("<HEX>", line)
    line = _DURATION.sub("<DUR>", line)
    line = _SIZE.sub("<SIZE>", line)
    line = _PERCENT.sub("<PCT>", line)
    line = _ID_PAIR.sub(_id_pair, line)
    line = _ID_PREFIX.sub(lambda m: m["prefix"] + "-<NUM>", line)
    line = _NAMED_NUMBER.sub(lambda m: m["word"] + "<NUM>", line)
    line = _PREFIXED_NUMBER.sub(lambda m: m["prefix"] + ":<NUM>", line)
    line = _NUMBER.sub("<NUM>", line)
    return _PROTECTED.sub(lambda m: kept[ord(m[1]) - 97], line)


def exception_type(lines: list[str]) -> Optional[str]:
    """The last exception type named in the lines after the first, if any."""
    for line in reversed(lines):
        match = _EXCEPTION.match(line)
        if match:
            return match["type"].rsplit(".", 1)[-1]
    return None


def template_of(message: str) -> str:
    """The template for a stored message."""
    lines = [line for line in message.split("\n") if line.strip()]
    if not lines:
        return ""
    template = normalise_line(lines[0])
    ending = exception_type(lines[1:])
    if ending and ending not in template:
        template += f" | {ending}"
    return template[:MAX_TEMPLATE_CHARS]


def hash_template(template: str) -> str:
    return HASH_PREFIX + hashlib.sha256(template.encode("utf-8")).hexdigest()[:16]


def template_hash(message: str) -> Optional[str]:
    """The stored value for a message, or None for an empty one."""
    template = template_of(message)
    return hash_template(template) if template else None


def is_current(value: Optional[str]) -> bool:
    return bool(value) and value.startswith(HASH_PREFIX)


# Correlation identifiers -----------------------------------------------------
#
# Three kinds are told apart, because they are not interchangeable: a trace id
# follows one operation across services, a correlation id is an application's
# own thread through related work, and a request id usually names one hop (and
# some gateways reuse it downstream, some do not). One column holds one value, so
# an entry that carries several keeps the most specific: trace, then correlation,
# then request. The kind is part of the stored value ("trace:abc..."), so a
# request id is never matched with a trace id that happens to look the same.
# Limitation: if service A logs only request_id=X and service B logs only
# trace_id=X for the same operation, they are not linked.

_KEYS = {
    "trace": r"traceparent|trace[_-]?id|x-b3-traceid",
    "corr": r"correlation[_-]?id|x-correlation-id",
    "req": r"request[_-]?id|x-request-id|req[_-]?id",
}
_ID_FIELD = re.compile(
    r"(?i)(?<![\w.-])\"?(?P<key>" + "|".join(f"(?P<{kind}>{pattern})" for kind, pattern in _KEYS.items()) + r")\"?\s*[=:]\s*\"?"
    r"(?P<value>[A-Za-z0-9][A-Za-z0-9._-]{7,127})"
)
_RANK = {"trace": 0, "corr": 1, "req": 2}
_NOT_IDS = {"undefined", "unknown", "null", "none", "missing", "redacted", "anonymous"}
MAX_CORRELATION_CHARS = 140
# An identifier column must never become a place where personal data collects:
# an address or the start of an e-mail address is not an identifier.
_ADDRESS_LIKE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$|^[0-9a-fA-F:]*:[0-9a-fA-F:]+$")


def correlation_id(raw: Optional[str]) -> Optional[str]:
    """
    The strongest identifier in a redacted raw line, as "kind:value", or None.

    Values must be 8 to 128 characters of [A-Za-z0-9._-], contain a digit, not be
    a single repeated character, and not be a placeholder word. A redaction
    marker is not a value (the brackets and colon stop the match), so a secret
    that was masked is never extracted. IP addresses and the first part of an
    e-mail address are refused too, since those are not redacted upstream.
    """
    if not raw:
        return None
    best: Optional[tuple[int, str]] = None
    for match in _ID_FIELD.finditer(raw[:20_000]):
        kind = next(kind for kind in _RANK if match[kind])
        value = match["value"]
        if kind == "trace" and match["key"].lower() == "traceparent":
            parts = value.split("-")
            value = parts[1] if len(parts) >= 3 else value
        after = raw[match.end("value"):match.end("value") + 1]
        if (
            value.lower() in _NOT_IDS
            or not re.search(r"\d", value)
            or len(set(value)) < 3
            or _ADDRESS_LIKE.match(value)
            or after in ("@", ".") and re.match(r"[.@]\w", raw[match.end("value"):match.end("value") + 2])
        ):
            continue
        candidate = (_RANK[kind], f"{kind}:{value}"[:MAX_CORRELATION_CHARS])
        if best is None or candidate[0] < best[0]:
            best = candidate
    return best[1] if best else None


def is_access_line(message: str) -> bool:
    """A web or gateway access line such as "GET /orders/12 200": it carries no service name of its own."""
    return bool(_ACCESS.match(template_of(message)) or re.match(r"^[A-Z]{3,7} \S+ \d{3}\b", message))
