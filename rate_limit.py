"""
Throttling of sign-in and sign-up attempts, and the client address it keys on.

What this is: a sliding window of recent failures per key, held in memory. It
slows guessing from one address and against one account, and it never locks an
account permanently: a key is blocked only while it has too many failures inside
the window, and the block ends by itself when they age out.

What it is not (docs/authentication.md):
- It is per process. It resets when the process restarts, and each worker keeps
  its own counts, so N workers allow roughly N times the limits. A shared store
  (for example the database or Redis) is needed before running several workers.
- A determined attacker with many addresses is not stopped by per-address limits.
- Throttling by account lets anyone who knows a username make that account's
  sign-in wait for up to one window. The per-account budget is therefore larger
  than the per-account-and-address one, and the block is temporary.

Keys never contain a password. Usernames are lower-cased and hashed so a
username typed into the password box does not sit in memory as plain text.
"""
import hashlib
import threading
import time
from collections import deque

from fastapi import Request

from config import settings

MAX_KEYS = 20_000


class FailureWindow:
    def __init__(self) -> None:
        self._events: dict[str, deque] = {}
        self._lock = threading.Lock()

    def _trim(self, key: str, now: float, window: float) -> deque:
        events = self._events.get(key)
        if events is None:
            return deque()
        while events and now - events[0] > window:
            events.popleft()
        if not events:
            self._events.pop(key, None)
        return events

    def count(self, key: str, window: float, now: float | None = None) -> int:
        now = time.monotonic() if now is None else now
        with self._lock:
            return len(self._trim(key, now, window))

    def retry_after(self, key: str, window: float, limit: int, now: float | None = None) -> int:
        """Seconds until the key has room again; 0 if it already has."""
        now = time.monotonic() if now is None else now
        with self._lock:
            events = self._trim(key, now, window)
            if len(events) < limit:
                return 0
            # Room appears when enough of the oldest events leave the window.
            index = len(events) - limit
            return max(1, int(window - (now - events[index])) + 1)

    def add(self, key: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            if len(self._events) >= MAX_KEYS and key not in self._events:
                self._evict(now)
            self._events.setdefault(key, deque()).append(now)

    def clear(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._events.clear()

    def _evict(self, now: float) -> None:
        window = max(settings.AUTH_RATE_WINDOW_SECONDS, 1)
        for key in list(self._events):
            events = self._events[key]
            while events and now - events[0] > window:
                events.popleft()
            if not events:
                del self._events[key]
        # Still full: drop the oldest-touched keys rather than grow without bound.
        while len(self._events) >= MAX_KEYS:
            self._events.pop(next(iter(self._events)))


failures = FailureWindow()


def _digest(value: str) -> str:
    return hashlib.sha256(value.strip().lower().encode("utf-8", "replace")).hexdigest()[:20]


def client_address(request: Request) -> str:
    """
    The caller's address. X-Forwarded-For is believed only when TRUSTED_PROXY_COUNT
    says how many proxies append to it, and then only the entry those proxies
    added is used (counting from the right), because everything left of it was
    written by the client and can be anything.
    """
    peer = request.client.host if request.client else "unknown"
    trusted = settings.TRUSTED_PROXY_COUNT
    if trusted <= 0:
        return peer
    forwarded = request.headers.get("x-forwarded-for", "")
    parts = [part.strip() for part in forwarded.split(",") if part.strip()]
    if len(parts) < trusted:
        return peer  # the header is shorter than the proxies promise: not trusted
    return parts[-trusted][:64]


def _keys(kind: str, address: str, username: str | None) -> dict[str, tuple[str, int]]:
    keys = {f"{kind}:ip:{address}": ("ip", 0)}
    if username:
        user = _digest(username)
        keys[f"{kind}:user:{user}"] = ("account", 0)
        keys[f"{kind}:pair:{user}:{address}"] = ("pair", 0)
    return keys


def _limits(kind: str) -> dict[str, int]:
    if kind == "login":
        return {
            "ip": settings.LOGIN_FAILURES_PER_IP,
            "account": settings.LOGIN_FAILURES_PER_ACCOUNT,
            "pair": settings.LOGIN_FAILURES_PER_ACCOUNT_AND_IP,
        }
    return {"ip": settings.SIGNUP_ATTEMPTS_PER_IP, "account": 10**9, "pair": 10**9}


def blocked_for(kind: str, address: str, username: str | None = None) -> int:
    """Seconds the caller must wait before trying again; 0 means go ahead."""
    if not settings.AUTH_RATE_LIMIT_ENABLED:
        return 0
    window = settings.AUTH_RATE_WINDOW_SECONDS
    limits = _limits(kind)
    wait = 0
    for key, (scope, _) in _keys(kind, address, username).items():
        wait = max(wait, failures.retry_after(key, window, limits[scope]))
    return wait


def record(kind: str, address: str, username: str | None = None) -> None:
    """Count one failed sign-in, or one sign-up attempt."""
    if not settings.AUTH_RATE_LIMIT_ENABLED:
        return
    for key in _keys(kind, address, username):
        failures.add(key)


def forgive(kind: str, address: str, username: str) -> None:
    """A correct password clears the account-and-address counter, not the address's."""
    failures.clear(f"{kind}:pair:{_digest(username)}:{address}")
