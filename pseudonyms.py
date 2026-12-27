"""
Keyed, per-workspace pseudonyms for personal data in log text.

Emails, IP addresses and usernames in log lines are replaced, wherever the text
leaves the stored log for a person's screen, a model prompt or a generated
answer, by a short tag such as <ip:3fa91c>. The tag is an HMAC of the value,
keyed by a key derived from the server secret AND the workspace id, so:

  * the same address gets the same tag throughout one workspace (a person can
    still see that one client made many requests, which is the diagnostic
    relationship that matters);
  * the same address gets a different tag in another workspace, so tags cannot
    be used to link people across workspaces;
  * the tag cannot be reversed or guessed back without the server secret.

This is masking at the display and model boundary. It does not change what is
stored: uploaded text is kept as secret-redacted text (log_parsing.redact_text),
so emails, addresses and usernames are still in the database, and any file
deleted from a workspace is deleted with them. Text stored before this feature
is not rewritten. Nothing here is a guarantee that every personal identifier is
found: the patterns cover common shapes only (see docs/privacy.md).
"""
import hashlib
import hmac
import re
from typing import Any

from config import settings

TAG_LENGTH = 6   # hex characters; short on purpose, so collisions are possible and tags are not identifiers

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+\b")
_IPV4 = re.compile(r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\w.])")
# Full form (eight groups) or compressed form (containing "::"); a clock time such as 10:05:00 is neither.
_IPV6 = re.compile(
    r"(?<![\w:])(?:(?:[0-9A-Fa-f]{1,4}:){7}[0-9A-Fa-f]{1,4}"
    r"|(?:[0-9A-Fa-f]{1,4}:)+:(?:[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{1,4})*)?)(?![\w:])")
# user=alice, username: bob, "user_name":"carol", for user dave, login of eve
_USER_PAIR = re.compile(
    r"(?i)(?P<key>(?<!<)\b(?:user(?:name)?|user_name|login|account|principal)\b[\"']?\s*[=:]\s*[\"']?)(?P<value>[A-Za-z0-9._@-]{2,64})")
_USER_WORDS = re.compile(r"(?i)(?P<key>\b(?:for|by|of) user\s+)(?P<value>[A-Za-z0-9._-]{2,64})")
_ALREADY = re.compile(r"^<(?:email|ip|user):[0-9a-f]+>$|^\[REDACTED:")


def _workspace_key(workspace_id: int) -> bytes:
    base = (settings.PSEUDONYM_KEY or settings.SECRET_KEY).encode()
    return hmac.new(base, f"pseudonyms:workspace:{workspace_id}".encode(), hashlib.sha256).digest()


def tag(kind: str, value: str, workspace_id: int) -> str:
    digest = hmac.new(_workspace_key(workspace_id), f"{kind}|{value.lower()}".encode(), hashlib.sha256).hexdigest()
    return f"<{kind}:{digest[:TAG_LENGTH]}>"


def mask(text: Any, workspace_id: int) -> Any:
    """Mask personal data in one string; anything else is returned unchanged."""
    if not isinstance(text, str) or not text or not settings.MASK_PERSONAL_DATA:
        return text

    def keep_key(kind):
        def replace(match):
            value = match.group("value")
            return match.group("key") + (value if _ALREADY.match(value) else tag(kind, value, workspace_id))
        return replace

    text = _EMAIL.sub(lambda m: tag("email", m.group(0), workspace_id), text)
    text = _USER_PAIR.sub(keep_key("user"), text)
    text = _USER_WORDS.sub(keep_key("user"), text)
    text = _IPV4.sub(lambda m: tag("ip", m.group(0), workspace_id), text)
    text = _IPV6.sub(lambda m: tag("ip", m.group(0), workspace_id), text)
    return text


def mask_structure(value: Any, workspace_id: int, skip: frozenset = frozenset()) -> Any:
    """Mask every string inside dicts and lists, leaving keys and the named fields alone."""
    if isinstance(value, str):
        return mask(value, workspace_id)
    if isinstance(value, list):
        return [mask_structure(item, workspace_id, skip) for item in value]
    if isinstance(value, dict):
        return {k: (v if k in skip else mask_structure(v, workspace_id, skip)) for k, v in value.items()}
    return value
