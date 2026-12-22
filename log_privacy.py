"""
Keep search text out of the web server's access log.

Uvicorn logs each request line with its query string, so `?q=...` or
`?query=...` would put whatever was searched for into the log. This filter keeps
the method, path, status and parameter names, and masks every value that is not
a plain number, flag, level or timestamp.

It only covers this process. A reverse proxy, load balancer or hosting platform
in front of it logs the full URL unless configured otherwise.
"""
import logging
import re
from urllib.parse import unquote_plus

MASK = "***"

_NUMBER = re.compile(r"-?\d{1,10}(?:\.\d{1,6})?")
_FLAG = re.compile(r"(?i)true|false|0|1")
_LEVEL = re.compile(r"(?i)debug|info|warn|error|fatal|unknown")
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?)?(?:Z|[+ -]\d{2}:?\d{2})?")

# Anything not listed, or not of this shape, is masked.
SAFE_VALUES = {
    "limit": _NUMBER, "offset": _NUMBER, "top_k": _NUMBER, "top_k_chunks": _NUMBER, "threshold": _NUMBER,
    "include_total": _FLAG, "include_raw": _FLAG, "include_unparsed": _FLAG,
    "level": _LEVEL, "start": _TIME, "end": _TIME,
}
_PLAIN_NAME = re.compile(r"[A-Za-z_]{1,32}")


def mask_query(path: str) -> str:
    """`/search?q=secret&limit=5` -> `/search?q=***&limit=5`."""
    base, mark, query = path.partition("?")
    if not mark:
        return path
    parts = []
    for part in query.split("&"):
        name, equals, value = part.partition("=")
        decoded = unquote_plus(name)
        if not equals:
            # A bare `?sometext` is all value.
            parts.append(MASK if part else "")
            continue
        shape = SAFE_VALUES.get(decoded)
        if value and not (shape and shape.fullmatch(unquote_plus(value))):
            value = MASK
        parts.append(f"{name if _PLAIN_NAME.fullmatch(decoded) else MASK}={value}")
    return f"{base}?{'&'.join(parts)}"


class MaskQueryStrings(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn's access record: (client, method, path with query, http version, status)
        if isinstance(record.args, tuple) and len(record.args) == 5 and isinstance(record.args[2], str):
            record.args = (*record.args[:2], mask_query(record.args[2]), *record.args[3:])
        return True


def install() -> None:
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(existing, MaskQueryStrings) for existing in logger.filters):
        logger.addFilter(MaskQueryStrings())
