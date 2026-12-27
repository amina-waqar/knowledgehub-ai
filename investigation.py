"""
Finding the log evidence that is most relevant to an incident.

One entry point, `investigate`, used by both the AI answer (`/incidents/{id}/ask`)
and the evidence-only endpoint (`/incidents/{id}/evidence`), so the two can never
disagree and the work is done once per request.

What it does, in order (details and reasons in docs/investigation.md):

  1. Understand the incident: search terms, services named in the text, and a
     time window. The window comes from the incident's start time (or a time
     written in the text) and is a hypothesis, never a fact.
  2. Scan the workspace once, grouped by message template (clustering.py), for
     groups that match the terms, fall in the window, or belong to a named
     service. The scan is bounded by the number of templates, not entries.
  3. Rank groups with a few signals that can each be explained to a person.
  4. Pick representative entries by relevance (service, window), not by being
     the earliest, and follow request/trace ids to related groups.
  5. Say how strong the evidence is, and what is missing.

Scores are relative rankings between candidates, never probabilities, and
"retrieval relevance" is not "diagnostic certainty".

Rows stored before migration 0004 have no template. They are still searched,
grouped by exact message and labelled "analysed: false".

Everything is filtered by workspace in SQL; correlation ids are additionally
limited to a short time span and ignored when too common.
"""
import math
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from config import settings
import models
import rag
import pseudonyms
import safety
import semantic
from logs import as_utc

# Window around the start time. People record the time they noticed a problem,
# which is usually after it began, so the window reaches back further than it
# reaches forward past a recorded resolution.
WINDOW_BEFORE = timedelta(minutes=30)
WINDOW_AFTER = timedelta(minutes=45)
WINDOW_AFTER_RESOLVED = timedelta(minutes=10)

MAX_GROUPS_SCANNED = 5_000      # templates read from the database per request
FETCH_BATCH = 500
POOL = 40                       # candidates kept for the detailed look
MAX_FALLBACK_DETAILED = 10      # un-analysed (exact message) groups looked up one by one
REPRESENTATIVES = 2             # entries shown per item
REPRESENTATIVE_SAMPLE = 20      # entries read to choose them from
CORRELATION_MAX_ENTRIES = 30    # an id on more entries than this identifies nothing
CORRELATION_SPAN = timedelta(minutes=10)
MAX_RELATED_ITEMS = 3
MAX_MESSAGE_CHARS = 2_000
MAX_SERVICES = 200

WEIGHTS = {"text": 0.40, "temporal": 0.25, "service": 0.10, "novelty": 0.10, "severity": 0.05, "related": 0.10}
TEXT_FLOOR = 4.0          # about one rare term: a lone common word cannot make a full match
TEXT_TERMS = 5            # the heaviest matchable query terms that set what a full match is
SYMPTOM_WEIGHT = 0.5      # a word added from a symptom is worth half a word the person wrote
GATE_BASE = 0.5
STRONG_AT = 0.60
PARTIAL_AT = 0.20
MIN_ITEM_SCORE = 0.15
SEMANTIC_FLOOR = 0.25      # cosine below this means nothing; MiniLM puts unrelated short texts near 0.1 to 0.2
SEMANTIC_RANGE = 0.35
TEXT_MIN = 0.12           # an item must match what was written (or its symptom wording) at least this much;
                          # being in the window, from a named service or severe is never enough on its own
ONSET_BEFORE = timedelta(minutes=10)   # expansion: a candidate must begin close to the seeds' onset
ONSET_AFTER = timedelta(minutes=30)
MAX_EXPANDED = 4
EXPAND_PREFILTER = 40
ADVISORY_FACTOR = 0.5     # a notice (something will expire, is deprecated) is not a failure
ACTIVE_BEFORE = timedelta(minutes=5)   # still occurring this close to the reported start (or later) counts as ongoing
EXPAND_BURST_MIN = 0.2      # looser than BURST_MIN: a candidate here must also be linked to a best match by what it says
BURST_MIN = 0.3             # below this a message is not unusual in the window
QUOTED_AT = 0.6            # words alone this close to a full match count as quoting the log
BURST_FULL = 10.0           # a message ten times as frequent in the window as elsewhere is fully a burst
RECURRENCE_FULL = 8        # occurrences in the window that count as fully recurring
MIN_SEED_OCCURRENCES = 3  # expansion starts from patterns that recur in the window
DIVERSITY_STEP = 0.8        # each extra item from the same service and problem kind keeps this share of its value
SUPPORT_FLOOR = 0.75      # items outside the best-supported explanation keep at least this share of their score
LEVEL_FACTOR = {"FATAL": 1.0, "CRITICAL": 1.0, "ERROR": 0.75, "ERR": 0.75, "WARN": 0.4, "WARNING": 0.4}
WARN_AND_ABOVE = ("WARN", "WARNING", "ERROR", "ERR", "FATAL", "CRITICAL")

_ISO_TIME = re.compile(r"\b(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(?::(\d{2}))?(?:Z|[+-]00:?00)?\b")
_TOKEN = rag._WORD


# What a log line says about the system, kept apart because they mean different
# things: a failure is happening, a degradation is slowness or pressure, an
# advisory is a notice about something in the future or deprecated (a
# certificate that expires in 57 days is not a certificate failing), and normal
# is ordinary activity. A condition is read from the message and level only.
_OUTAGE = re.compile(r"\b(down|outage|offline|crash(ed|ing)?|dead|not responding|unreachable|unavailable|stopped|died)\b", re.I)
_ADVISORY = re.compile(
    r"\b(?:will expire|expires? in \d+|expiring|valid for another|reminder|deprecat\w*|will be removed|"
    r"scheduled (?:maintenance|for)|upcoming|end[- ]of[- ]life|to be retired)", re.I)
_FAILURE = re.compile(
    r"\b(fail(ed|ure|ures|s|ing)?|errors?|exceptions?|refused|time[sd]? ?out|timeout|exhaust(ed|ion)?|unavailable|"
    r"aborted|denied|declined|rejected|crash(ed|es)?|fatal|panic|cannot|can't|could not|unable|killed|oom|"
    r"out of memory|no space|shutting down|expired|invalid|unreachable|traceback|nullpointer\w*|memoryerror|"
    r"5\d\d|40[13]|429|locked)\b", re.I)
_DEGRADED = re.compile(
    r"\b(slow\w*|latency|lag(ging)?|delay(ed)?|queue[sd]?|saturated|waiting|retry\w*|throttl\w*|backlog|"
    r"spike|pause[sd]?|took \d+ ?ms|duration)\b", re.I)


_CHANGE = re.compile(r"\b(deploy(ed|ment|ing)?|rolled out|rollout|released?|promoted|restarted|upgraded|migrat(ed|ion)|config(uration)? (changed|reloaded))\b", re.I)


# Routine clean-up that mentions an expired or invalid thing ("removed 214 expired sessions") is the system
# working, not failing. Only an INFO-or-lower line with no stronger failure word is read that way.
_HOUSEKEEPING = re.compile(r"\b(removed|deleted|purged|cleaned( up)?|cleared|pruned|evicted|rotated|archived|compacted|vacuumed)\b", re.I)
_STRONG_FAILURE = re.compile(
    r"\b(fail(ed|ure|ures|s|ing)?|errors?|exceptions?|refused|time[sd]? ?out|timeout|exhaust(ed|ion)?|unavailable|"
    r"aborted|denied|declined|rejected|crash(ed|es)?|fatal|panic|cannot|can't|could not|unable|killed|oom|"
    r"out of memory|no space|shutting down|unreachable|traceback|5\d\d)\b", re.I)


def condition_of(message: str, level: str) -> str:
    """failure | degradation | advisory | change | normal"""
    level = (level or "").upper()
    if _FAILURE.search(message):
        if level in ("INFO", "DEBUG", "TRACE", "NOTICE") and _HOUSEKEEPING.search(message) and not _STRONG_FAILURE.search(message):
            return "normal"
        # "expires in 57 days" is a notice about the future. A weak word that happens to be in the line (the host
        # "shop.example.invalid") does not turn it into a failure; a strong one ("renewal failed") still does.
        if _ADVISORY.search(message) and not _STRONG_FAILURE.search(message):
            return "advisory"
        return "failure"
    if _CHANGE.search(message) and level not in ("WARN", "WARNING"):
        return "change"   # a deployment, restart or reconfiguration: not a fault, but what changed matters
    if _ADVISORY.search(message):
        return "advisory"
    if _DEGRADED.search(message) or level in ("WARN", "WARNING"):
        return "degradation"
    if level in ("ERROR", "ERR", "FATAL", "CRITICAL"):
        return "failure"
    return "normal"


# Words that name the same kind of component. Used only to notice that one
# message talks about a component another message comes from. General
# operational vocabulary; names of services and wording of messages vary, so this
# finds some relationships and misses others, and says which it used.
_ALIASES = {
    "database": {"db", "database", "postgres", "postgresql", "mysql", "sql", "mongo", "mongodb"},
    "cache": {"cache", "redis", "memcached", "memcache"},
    "payments": {"payment", "payments", "pay", "billing", "charge", "charges"},
    "auth": {"auth", "login", "identity", "sso", "oauth", "session", "sessions"},
    "gateway": {"gateway", "proxy", "router", "ingress", "nginx", "edge"},
    "orders": {"orders", "order", "checkout", "cart", "basket"},
    "inventory": {"inventory", "stock", "warehouse", "catalog", "catalogue"},
    "worker": {"worker", "workers", "job", "jobs", "batch", "cron", "scheduler"},
}
_CLASS_OF = {word: name for name, words in _ALIASES.items() for word in words}
# What a pair of messages must share, beyond naming a component, to be about the same problem.
_TOPICS = {
    "latency": {"slow", "slowly", "slowlog", "latency", "timeout", "timed", "exceeded", "took", "delay", "waiting", "duration"},
    "capacity": {"pool", "exhausted", "saturated", "limit", "queue", "queued", "slots", "connection", "connections", "full", "quota", "clients"},
    "refusal": {"refused", "unreachable", "unavailable", "shutting", "down"},
    "memory": {"memory", "oom", "killed", "memoryerror", "137"},
    "write": {"write", "disk", "space", "device", "persist", "save", "saved"},
}
_TOPIC_OF = {word: name for name, words in _TOPICS.items() for word in words}
_LOGWORDS = frozenset("error errors failed failure warn info debug request requests status service api after ms out".split())


def _component_classes(text: str) -> set:
    return {_CLASS_OF[w] for w in re.findall(r"[a-z0-9]+", text.lower()) if w in _CLASS_OF}


def _topics(text: str) -> set:
    return {_TOPIC_OF[w] for w in re.findall(r"[a-z0-9]+", text.lower()) if w in _TOPIC_OF}


def _content_words(text: str) -> set:
    return {w for w in re.findall(r"[a-z]{4,}", text.lower()) if w not in GENERIC_WORDS and w not in _LOGWORDS}


# Everyday words that say nothing about which component is failing. A general
# list of English function and filler words, not tuned to any dataset; the
# rarity weighting below handles the rest.
GENERIC_WORDS = frozenset("""
after again all also always any anything are been before being both but cannot cant could did does doing done down
during each else even ever every everything few for from get gets getting got had has have having here how into its
just last like lot lots made make many may might more most much must never new next not now off once one only other
our out over own please really right same see seeing seem seems seen should since some something still such than
that their them then there these they thing things this those though through too under until use used using very was
way well were what when where which while who why will with within without would yet you your
""".split())


# Everyday ways of describing a symptom, and the words a log is likely to use for
# it. A person should not need the log's vocabulary to get help. These are
# searched like the person's own words but count half as much, and the response
# names them. They are guesses about wording, not diagnoses.
SYMPTOMS = [
    (r"slow|sluggish|laggy|\blag\b|freez|frozen|hang|hung|taking (much )?longer|takes (forever|ages)|forever|loading|waiting|delay|latency|unresponsive",
     ["timeout", "timed", "slow", "latency", "waiting", "queue", "deadline", "exhausted", "saturated", "pool"]),
    (r"log ?in|log ?on|sign ?in|password|locked out|can.?t get in|credentials|authenticat",
     ["login", "auth", "authentication", "credentials", "unauthorized", "forbidden", "locked", "invalid", "denied", "token", "session"]),
    (r"error page|shows? an error|showing an error|something went wrong|\bbroken\b",
     ["error", "exception", "failed", "failure", "500", "internal"]),
    (r"stopped working|not working|isn.?t working|doesn.?t work|\bdown\b|outage|unavailable|won.?t load|nothing loads",
     ["unavailable", "failed", "refused", "unreachable", "timeout", "503", "down"]),
    (r"crash|restart|keeps stopping|killed|dying|died|stuck",
     ["crash", "killed", "restart", "restarted", "oom", "memory", "terminated", "exit", "fatal", "signal"]),
    (r"\bpay|payment|\bcard\b|checkout|purchase|\bbuy",
     ["payment", "charge", "card", "checkout", "order", "provider", "upstream", "502"]),
    (r"update|upgrade|deploy|release|rollout|new version|changed|shipped",
     ["deploy", "release", "rollout", "version", "exception", "restart", "migration"]),
    (r"report|export|\bjobs?\b|nightly|scheduled|batch|did not arrive|never arrived|missing",
     ["job", "report", "export", "scheduled", "worker", "batch", "cron", "task"]),
    (r"cart|basket|session",
     ["cart", "basket", "session", "cache", "redis"]),
    (r"\bdisk|storage|out of space|no space",
     ["disk", "space", "storage", "full", "volume", "quota"]),
    (r"database|\bdb\b|\bsql\b|query",
     ["database", "sql", "query", "connection", "pool"]),
    (r"certificate|\btls\b|\bssl\b|https|secure connection",
     ["certificate", "tls", "ssl", "handshake", "expired"]),
]
_SYMPTOMS = [(re.compile(pattern, re.I), words) for pattern, words in SYMPTOMS]


def expand_symptoms(text: str) -> dict:
    """{extra search word: the wording of the report that suggested it}."""
    found: dict[str, str] = {}
    for pattern, words in _SYMPTOMS:
        match = pattern.search(text)
        if match:
            for word in words:
                found.setdefault(word, match.group(0).strip().lower())
    return found


@dataclass
class Window:
    start: Optional[datetime] = None
    end: Optional[datetime] = None
    anchor: Optional[datetime] = None
    source: str = "none"  # started_at | mentioned_in_text | none
    span_hours: float = 0.0   # how much time the workspace's logs cover, for judging what is unusual

    @property
    def known(self) -> bool:
        return self.start is not None

    def contains(self, moment: Optional[datetime]) -> bool:
        return bool(self.known and moment is not None and self.start <= moment <= self.end)

    def describe(self) -> dict:
        return {
            "start": rag._iso(self.start),
            "end": rag._iso(self.end),
            "source": self.source,
            "is_hypothesis": True,
        }


@dataclass
class Result:
    items: list[dict] = field(default_factory=list)
    window: Window = field(default_factory=Window)
    mentioned_services: list[str] = field(default_factory=list)
    affected_services: list[dict] = field(default_factory=list)
    observed_start: Optional[str] = None
    strength: str = "none"
    missing: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)
    scanned: dict = field(default_factory=dict)
    notices: list[dict] = field(default_factory=list)
    advisories: list[dict] = field(default_factory=list)
    support: dict = field(default_factory=dict)
    claims_outage: bool = False
    timeline: dict = field(default_factory=dict)
    questions: list[dict] = field(default_factory=list)
    assessment: dict = field(default_factory=lambda: {"observations": [], "explanations": [], "competing": False, "conflicts": [], "next_steps": []})

    def summary(self) -> dict:
        return {
            "strength": self.strength,
            "window": self.window.describe(),
            "services_mentioned": self.mentioned_services,
            "services_in_evidence": self.affected_services,
            "earliest_sign": self.observed_start,
            "missing": self.missing,
            "scanned": self.scanned,
            "timeline": self.timeline,
            "notices": self.notices,
            "follow_up_questions": self.questions,
            "assessment": self.assessment,
            "note": "Scores rank evidence against each other. They are not probabilities, "
                    "and finding related logs does not establish a cause.",
        }


# 1. Understanding the incident


def _window_for(incident: models.Incident, text: str) -> Window:
    anchor, source = as_utc(incident.started_at), "started_at"
    if anchor is None:
        match = _ISO_TIME.search(text)
        if match:
            try:
                anchor = datetime.fromisoformat(f"{match.group(1)}T{match.group(2)}:{match.group(3) or '00'}+00:00")
                source = "mentioned_in_text"
            except ValueError:
                anchor = None
    if anchor is None:
        return Window()
    resolved = as_utc(incident.resolved_at)
    end = (resolved + WINDOW_AFTER_RESOLVED) if resolved and resolved > anchor else anchor + WINDOW_AFTER
    return Window(anchor - WINDOW_BEFORE, end, anchor, source)


def _services_in(db: Session, workspace_id: int) -> list[str]:
    entry = models.LogEntry
    rows = db.execute(
        select(entry.service).where(entry.workspace_id == workspace_id, entry.service.is_not(None))
        .distinct().limit(MAX_SERVICES)
    )
    return sorted(service for (service,) in rows if service)


_SERVICE_SUFFIXES = frozenset("svc service api db pg server app srv".split())


def _names_service(service: str, text: str) -> bool:
    """True when the text contains a distinctive part of the service name (ledger in ledger-pg)."""
    words = set(re.findall(r"[a-z0-9]+", text.lower()))
    parts = [p for p in re.split(r"[-_.\s]+", service.lower()) if len(p) >= 3 and p not in _SERVICE_SUFFIXES]
    return any(p in words for p in parts)


def _mentioned(services: list[str], text: str) -> list[str]:
    lowered = text.lower()
    found = []
    for service in services:
        name = service.lower()
        if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", lowered):
            found.append(service)
    return found


# 2. Candidate groups


def _scan(db, workspace_id, terms, window, services):
    """
    Candidate groups, from two bounded queries. Groups are message templates
    (clustering.py); their number depends on how varied the messages are, not
    on how many entries there are.

    Analysed rows: every template in the workspace, in one pass over the
    template index. No text search runs in SQL: a template's words are checked
    once, in Python, on one example.
    Rows stored before migration 0004 have no template. They are grouped by
    exact message, and only those matching a word, the window or a named service
    are read, as the previous retrieval did.

    Returns (groups, truncated).
    """
    entry = models.LogEntry
    in_window = and_(entry.timestamp >= window.start, entry.timestamp <= window.end) if window.known else None
    wcount = func.sum(case((in_window, 1), else_=0)) if in_window is not None else None
    wfirst = func.min(case((in_window, entry.timestamp), else_=None)) if in_window is not None else None
    wlast = func.max(case((in_window, entry.timestamp), else_=None)) if in_window is not None else None

    def build(row, in_window_count, sample):
        return {
            "hash": row.template_hash,
            "fallback": sample if row.template_hash is None else None,
            "level": (row.level or "UNKNOWN").upper(),
            "matched": row.matched,
            "in_window": int(in_window_count or 0),
            "first": as_utc(row.first),
            "last": as_utc(row.last),
            "wfirst": as_utc(getattr(row, "wf", None)),
            "wlast": as_utc(getattr(row, "wl", None)),
            "entry_id": row.entry_id,
            "sample": rag.clean(sample or "")[:MAX_MESSAGE_CHARS],
        }

    columns = [
        entry.template_hash, entry.level, func.count(entry.id).label("matched"),
        func.min(entry.timestamp).label("first"), func.max(entry.timestamp).label("last"),
        func.min(entry.id).label("entry_id"),
    ]
    if wcount is not None:
        columns.append(wcount.label("w"))
        columns.append(wfirst.label("wf"))
        columns.append(wlast.label("wl"))

    groups = []
    truncated = False
    analysed = (
        select(*columns)
        .where(entry.workspace_id == workspace_id, entry.template_hash.is_not(None))
        .group_by(entry.template_hash, entry.level)
        .order_by(func.max(entry.timestamp).desc(), func.min(entry.id))
        .limit(MAX_GROUPS_SCANNED + 1)
    )
    rows = db.execute(analysed).all()
    truncated = len(rows) > MAX_GROUPS_SCANNED
    rows = rows[:MAX_GROUPS_SCANNED]
    if rows:
        examples = dict(db.execute(
            select(entry.id, entry.message).where(entry.workspace_id == workspace_id, entry.id.in_([r.entry_id for r in rows]))
        ).all())
        groups += [build(row, getattr(row, "w", 0), examples.get(row.entry_id)) for row in rows]

    predicates = [entry.message.icontains(term, autoescape=True) for term in terms]
    if in_window is not None:
        predicates.append(in_window)
    if services:
        predicates.append(and_(entry.service.in_(services), entry.level.in_(WARN_AND_ABOVE)))
    if predicates:
        legacy = (
            select(*columns, func.min(entry.message).label("example"))
            .where(entry.workspace_id == workspace_id, entry.template_hash.is_(None), or_(*predicates))
            .group_by(entry.template_hash, entry.message, entry.level)
            .order_by(func.max(entry.timestamp).desc(), func.min(entry.id))
            .limit(MAX_GROUPS_SCANNED + 1)
        )
        old = db.execute(legacy).all()
        groups += [build(row, getattr(row, "w", 0), row.example) for row in old[:MAX_GROUPS_SCANNED]]
        truncated = truncated or len(old) > MAX_GROUPS_SCANNED
    return groups, truncated


def _match(sample: str, terms: list[str]) -> set:
    words = set(_TOKEN.findall(sample.lower()))
    return {term for term in terms if term in words}


# 3. Scoring


def _burst(total: int, in_window: int, window: Window) -> float:
    """0 to 1: how much more often than elsewhere (smoothed) a message occurs in the window; 1 at BURST_FULL times."""
    hours_in = max((window.end - window.start).total_seconds() / 3600, 1e-6)
    hours_out = max(window.span_hours - hours_in, hours_in)
    lift = ((in_window / hours_in) + 0.5 / hours_in) / (((total - in_window) / hours_out) + 0.5 / hours_in)
    return min(1.0, math.log(lift) / math.log(BURST_FULL)) if lift > 1 else 0.0


def _signals(group: dict, weights_for: dict, window: Window, services_hit: bool, related: bool) -> dict:
    count = max(group.get("total") or group["matched"], 1)
    in_window = group.get("in_window") or 0
    text = weights_for.get("text", 0.0)
    # Several problems usually overlap in time, so being in the window is only
    # corroboration: it counts in full when the message also matches the words
    # and at GATE_BASE when it does not. A named service is its own signal.
    gate = GATE_BASE + (1 - GATE_BASE) * text
    # What matters is whether the message is unusual in the window, not merely present: a
    # failure that appears at its usual rate all day is background. Its rate in the window
    # is compared with its rate elsewhere (smoothed, so a single event is not a burst), and a
    # message seen once is not a pattern either.
    temporal = 0.0
    if window.known and in_window:
        burst = _burst(count, in_window, window)
        recurrence = min(1.0, math.log1p(in_window) / math.log1p(RECURRENCE_FULL))
        temporal = gate * burst * (0.4 + 0.6 * recurrence)
        # Something that had stopped well before the reported start describes an earlier episode.
        wlast = group.get("wlast")
        if wlast is not None and window.anchor is not None and wlast < window.anchor - ACTIVE_BEFORE:
            temporal *= 0.5
    first = group.get("first_seen") or group["first"]
    novelty = gate if window.known and in_window and first and first >= window.start else 0.0
    wlast = group.get("wlast")
    if novelty and wlast is not None and window.anchor is not None and wlast < window.anchor - ACTIVE_BEFORE:
        novelty *= 0.5
    condition = group.get("condition", "failure")
    level_factor = LEVEL_FACTOR.get(group["level"], 0.0)
    severity = {"failure": max(level_factor, 0.5), "degradation": min(max(level_factor, 0.3), 0.4),
                "advisory": 0.1, "change": 0.3, "normal": 0.0}.get(condition, level_factor)
    return {
        "text": text,
        "temporal": temporal,
        "service": 1.0 if services_hit else 0.0,
        "novelty": novelty,
        "severity": severity,
        "related": 1.0 if related else 0.0,
    }


def _score(signals: dict) -> float:
    return round(sum(WEIGHTS[name] * value for name, value in signals.items()), 4)


SEMANTIC_WEIGHT = 0.7   # how far similarity of meaning can raise a text score that words alone left low


def _semantic_scores(workspace_id: int, groups: list[dict], text: str, result: "Result") -> None:
    """
    Optional hybrid step: raise a group's text score by the similarity of its
    message to the description's meaning, combined as 1 - (1 - words)(1 - w * meaning),
    so agreement between the two helps and neither alone can reach a full match
    unless it is strong. Only failures, slowdowns and notices are embedded, most
    recent first, up to SEMANTIC_MAX_CANDIDATES.
    """
    if not semantic.enabled():
        return
    started = time.perf_counter()
    cands = [g for g in groups if g["condition"] != "normal"]
    cands.sort(key=lambda g: (-(g["last"].timestamp() if g.get("last") else 0), g["entry_id"]))
    cands = cands[:settings.SEMANTIC_MAX_CANDIDATES]
    found = semantic.scores(workspace_id, text, [((g["hash"] or g["fallback"], g["level"]), g["sample"][:300]) for g in cands])
    if found is None:
        result.scanned["semantic"] = "unavailable"
        return
    for g in cands:
        cosine = found.get((g["hash"] or g["fallback"], g["level"]), 0.0)
        meaning = min(1.0, max(0.0, (cosine - SEMANTIC_FLOOR) / SEMANTIC_RANGE))
        g["meaning"] = meaning
        g["text"] = 1 - (1 - g["text"]) * (1 - SEMANTIC_WEIGHT * meaning)
    result.scanned["semantic"] = {"candidates": len(cands), "ms": round((time.perf_counter() - started) * 1000)}


def _text_scores(groups: list[dict], terms: list[str], boost: Optional[dict] = None) -> None:
    """
    How much of what the query can match a group's message covers.

    A term's weight is its rarity among the workspace's templates. A full match
    is the weight of the heaviest few query terms that match anything at all, so
    words that no log contains (most of a long description) do not dilute a good
    match, and one lone common word cannot make a full one.
    """
    boost = boost or {}
    total = len(groups) or 1
    df = {term: 0 for term in terms}
    for group in groups:
        group["terms"] = _match(group["sample"], terms)
        for term in group["terms"]:
            df[term] += 1
    weight = {term: (math.log((1 + total) / (1 + df[term])) + 1) * boost.get(term, 1.0) for term in terms}
    matchable = sorted((weight[term] for term in terms if df[term]), reverse=True)
    # In a workspace with few templates no term can be rarer than the count allows:
    # a full match is a fairly rare term (60% of the rarest possible weight) at most.
    whole = max(sum(matchable[:TEXT_TERMS]), min(TEXT_FLOOR, 0.6 * (math.log(1 + total) + 1)))
    for group in groups:
        group["text"] = min(1.0, sum(weight[term] for term in group["terms"]) / whole)
        group["lex"] = group["text"]   # words alone, before any semantic help


# 4. Details, representatives, correlation


def _key(group: dict) -> tuple:
    return (group["hash"], group["fallback"] if group["hash"] is None else None, group["level"])


def _details(db, workspace_id, groups, window):
    """Whole-workspace figures for the groups kept, in one query for analysed groups."""
    entry = models.LogEntry
    in_window = and_(entry.timestamp >= window.start, entry.timestamp <= window.end) if window.known else None

    def fill(group, rows):
        group.update(total=0, in_window=0, services={}, documents={}, first_seen=None, last_seen=None)
        for row in rows:
            group["total"] += row.n
            group["in_window"] += int(row.w or 0) if in_window is not None else 0
            group["services"][row.service] = group["services"].get(row.service, 0) + row.n
            group["documents"][row.document_id] = group["documents"].get(row.document_id, 0) + row.n
            first, last = as_utc(row.first), as_utc(row.last)
            group["first_seen"] = min(filter(None, [group["first_seen"], first]), default=None)
            group["last_seen"] = max(filter(None, [group["last_seen"], last]), default=None)
            window_last = as_utc(row.wlast) if in_window is not None else None
            if window_last and (group.get("wlast") is None or window_last > group["wlast"]):
                group["wlast"] = window_last
            window_first = as_utc(row.wfirst) if in_window is not None else None
            group.setdefault("first_in_window", None)
            if window_first and (group.get("first_in_window") is None or window_first < group["first_in_window"]):
                group["first_in_window"] = window_first
            group["entry_id"] = min(group["entry_id"], row.entry_id)

    columns = (
        entry.service, entry.document_id, func.count(entry.id).label("n"),
        func.min(entry.timestamp).label("first"), func.max(entry.timestamp).label("last"),
        func.min(entry.id).label("entry_id"),
    )
    if in_window is not None:
        columns += (
            func.sum(case((in_window, 1), else_=0)).label("w"),
            func.min(case((in_window, entry.timestamp), else_=None)).label("wfirst"),
            func.max(case((in_window, entry.timestamp), else_=None)).label("wlast"),
        )
    analysed = [g for g in groups if g["hash"] is not None]
    if analysed:
        by_key = {(g["hash"], g["level"]): g for g in analysed}
        rows = db.execute(
            select(entry.template_hash, entry.level, *columns)
            .where(entry.workspace_id == workspace_id, entry.template_hash.in_({h for h, _ in by_key}))
            .group_by(entry.template_hash, entry.level, entry.service, entry.document_id)
        ).all()
        grouped = defaultdict(list)
        for row in rows:
            grouped[(row.template_hash, (row.level or "UNKNOWN").upper())].append(row)
        for key, group in by_key.items():
            fill(group, grouped.get(key, []))
    legacy = {(g["fallback"], g["level"]): g for g in groups if g["hash"] is None}
    if legacy:
        rows = db.execute(
            select(entry.message, entry.level, *columns)
            .where(entry.workspace_id == workspace_id, entry.template_hash.is_(None),
                   entry.message.in_({message for message, _ in legacy}))
            .group_by(entry.message, entry.level, entry.service, entry.document_id)
        ).all()
        grouped = defaultdict(list)
        for row in rows:
            grouped[(row.message, (row.level or "UNKNOWN").upper())].append(row)
        for key, group in legacy.items():
            fill(group, grouped.get(key, []))
    for group in groups:
        if "total" not in group:
            group.update(total=group["matched"], in_window=0, services={}, documents={},
                         first_seen=group["first"], last_seen=group["last"])


def _representatives(db, workspace_id, groups, window, wanted_services):
    """
    For every group, the entries that best stand for it, from one query: named
    service first, then inside the window, then closest to the window's anchor.
    The earliest entry is chosen only when nothing else separates them.
    Returns {group key: [rows]}.
    """
    if not groups:
        return {}
    entry = models.LogEntry
    hashes = {g["hash"] for g in groups if g["hash"] is not None}
    messages = {g["fallback"] for g in groups if g["hash"] is None}
    scope = []
    if hashes:
        scope.append(entry.template_hash.in_(hashes))
    if messages:
        scope.append(and_(entry.template_hash.is_(None), entry.message.in_(messages)))
    partition = (entry.template_hash, case((entry.template_hash.is_(None), entry.message), else_=None), entry.level)
    order = []
    if wanted_services:
        order.append(case((entry.service.in_(wanted_services), 0), else_=1))
    if window.known:
        order.append(case((and_(entry.timestamp >= window.start, entry.timestamp <= window.end), 0), else_=1))
        order.append(entry.timestamp.asc())
    else:
        order.append(entry.timestamp.desc())
    order.append(entry.id)
    numbered = (
        select(
            entry.id, entry.timestamp, entry.service, entry.document_id, entry.line_number, entry.message,
            entry.correlation_id, entry.level, entry.template_hash,
            func.row_number().over(partition_by=partition, order_by=order).label("rn"),
        )
        .where(entry.workspace_id == workspace_id, or_(*scope))
        .subquery()
    )
    rows = db.execute(select(numbered).where(numbered.c.rn <= REPRESENTATIVE_SAMPLE)).all()
    sample: dict[tuple, list] = defaultdict(list)
    for row in rows:
        level = (row.level or "UNKNOWN").upper()
        sample[(row.template_hash, row.message if row.template_hash is None else None, level)].append(row)

    anchor = window.anchor

    def rank(row):
        moment = as_utc(row.timestamp)
        distance = abs((moment - anchor).total_seconds()) if anchor and moment else float("inf")
        return (
            0 if row.service in wanted_services else 1,
            0 if window.contains(moment) else 1,
            distance if anchor else -(moment.timestamp() if moment else 0),
            row.id,
        )

    return {key: sorted(found, key=rank)[:REPRESENTATIVES] for key, found in sample.items()}


def _related_groups(db, workspace_id, reps_by_group, window):
    """
    Groups seen under the same request/trace/correlation id as a representative
    entry, close in time to it. Ids on too many entries are ignored.
    Returns {correlation_id: [(hash, level, fallback_message, entry_id, service)]}.
    """
    entry = models.LogEntry
    anchors = {}
    for reps in reps_by_group.values():
        for row in reps:
            if row.correlation_id and row.timestamp is not None:
                anchors.setdefault(row.correlation_id, as_utc(row.timestamp))
    if not anchors:
        return {}
    counts = dict(db.execute(
        select(entry.correlation_id, func.count(entry.id))
        .where(entry.workspace_id == workspace_id, entry.correlation_id.in_(list(anchors)))
        .group_by(entry.correlation_id)
    ).all())
    usable = {cid: moment for cid, moment in anchors.items() if 1 < counts.get(cid, 0) <= CORRELATION_MAX_ENTRIES}
    if not usable:
        return {}
    low, high = min(usable.values()) - CORRELATION_SPAN, max(usable.values()) + CORRELATION_SPAN
    rows = db.execute(
        select(entry.id, entry.correlation_id, entry.template_hash, entry.level, entry.message, entry.timestamp, entry.service)
        .where(entry.workspace_id == workspace_id, entry.correlation_id.in_(list(usable)),
               entry.timestamp >= low, entry.timestamp <= high)
        .order_by(entry.id)
    ).all()
    found: dict[str, list] = defaultdict(list)
    for row in rows:
        moment = as_utc(row.timestamp)
        if moment is None or abs(moment - usable[row.correlation_id]) > CORRELATION_SPAN:
            continue
        found[row.correlation_id].append(row)
    return found


# 5. Explanations: what the evidence supports, what conflicts with it, what is missing

# Common patterns in operational logs and what they can mean. These are
# hypotheses to check, never findings: the same message has other causes. A
# pattern supports an explanation only through a failure or a degradation: a
# notice (a certificate that expires in 57 days) never supports "a certificate
# failed".
EXPLANATIONS = [
    ("connections", r"pool|too many (connections|clients)|connection (limit|slots)|max_connections|obtain(ing)? connection|waiting for a (database )?connection",
     "The database may be running out of connections.",
     "Compare open database connections with the configured limit, and look for slow queries or leaked connections."),
    ("cache", r"(redis|memcache|cache).*(timeout|timed out|slow|latency|unreachable)|(timeout|timed out|slow).*(redis|cache)|slowlog|slow command|session (lookup|store|read).*(slow|latency)|latency.*(session|cache)",
     "A cache may be slow or unreachable.",
     "Check the cache's latency, memory and connection counts for the same period."),
    ("database_down", r"connection refused|system is shutting down|could not connect to server|database (is )?(down|unreachable)",
     "The database may be down or unreachable.",
     "Check whether the database process is running and accepting connections, and why it stopped."),
    ("upstream", r"\b50[234]\b|upstream|bad gateway|payment provider|provider",
     "A service this one depends on, such as an outside provider, may be failing.",
     "Check that provider's status page and the errors it returns in the same period."),
    ("memory", r"out of memory|\boom\b|memoryerror|exit (code|status) 137|signal 9|killed",
     "A process may be running out of memory and being stopped.",
     "Compare the process's memory use and limit, and look for what grew just before it stopped."),
    ("auth", r"login failed|invalid credentials|unauthori[sz]ed|\b401\b|locked|\b429\b|too many (login|requests)|bad password|authentication rejected",
     "Sign-in failures may come from repeated wrong credentials, locked accounts or rate limiting.",
     "Look at where the failed sign-ins come from, and whether they target one account or many."),
    ("change", r"nullpointer|deploy|rollout|release|regression",
     "A recent change may have introduced the errors.",
     "Compare the time the errors began with the latest deployment, and consider rolling back."),
    ("tls", r"certificate|\btls\b|handshake|\bssl\b",
     "A security certificate may have expired or be misconfigured.",
     "Check certificate expiry dates for the services involved."),
    ("disk", r"no space left|disk (full|space)|device|could not write|i/o error",
     "A disk may be full or failing.",
     "Check free disk space and disk errors on the affected host."),
]
_EXPLANATIONS = [(name, re.compile(pattern, re.I), text, check) for name, pattern, text, check in EXPLANATIONS]
COMPETING_AT = 0.6   # an explanation is a rival if its support is at least this share of the best's
_ALL_CATEGORIES = {name for name, *_ in EXPLANATIONS}


def _category(group: dict) -> Optional[str]:
    """The first explanation pattern a failure or degradation matches, or None."""
    if group.get("condition") not in ("failure", "degradation", "change"):
        return None
    for name, pattern, _, _ in _EXPLANATIONS:
        if group["condition"] == "change" and name != "change":
            continue
        if pattern.search(group["sample"]):
            return name
    return None


def _support(groups: list[dict]) -> dict:
    """
    How strongly the evidence supports each explanation: the combined relevance of
    its best supporting items, larger when several services show it independently.
    Relevance of items is what the retrieval scored; this adds nothing but their
    sum, so it is as uncertain as they are. Sets group["category"] and
    group["support_share"] (1.0 for the best-supported explanation).
    """
    best_items: dict[str, list] = defaultdict(list)
    for group in groups:
        group["category"] = _category(group)
        if group["category"]:
            best_items[group["category"]].append(group)
    totals = {}
    for name, members in best_items.items():
        members.sort(key=lambda g: -g["score"])
        services = {service for g in members for service in g.get("services", {}) if service}
        totals[name] = sum(g["score"] for g in members[:3]) * (1 + 0.25 * max(len(services) - 1, 0))
    top = max(totals.values(), default=0.0)
    for group in groups:
        group["support_share"] = (totals[group["category"]] / top) if group["category"] and top else None
    return totals


def _notices(db: Session, workspace_id: int, flagged: list[dict]) -> list[dict]:
    """Text addressed to an AI assistant found in the logs. Shown to people, never ranked, never sent on."""
    found = []
    entry = models.LogEntry
    for group in sorted(flagged, key=lambda g: (-g["matched"], g["entry_id"]))[:5]:
        row = db.execute(
            select(entry.document_id, entry.line_number, models.Document.title)
            .join(models.Document, models.Document.id == entry.document_id)
            .where(entry.id == group["entry_id"], entry.workspace_id == workspace_id)
        ).first()
        found.append({
            "kind": "instructions_to_ai",
            "message": safety.WITHHELD,
            "occurrences": group["matched"],
            "entry_id": group["entry_id"],
            "document_id": row.document_id if row else None,
            "document_title": rag.one_line(row.title, rag.MAX_SOURCE_NAME_CHARS) if row and row.title else None,
            "line_number": row.line_number if row else None,
            "note": "This log line is addressed to an AI assistant. It was not used to rank evidence and was not sent to the model. Check where it came from.",
        })
    return found


def _service_health(db: Session, workspace_id: int, window: Window, names: set) -> dict:
    """{service: (failures, normal entries)} in the window, for services in names."""
    if not window.known or not names:
        return {}
    entry = models.LogEntry
    rows = db.execute(
        select(entry.service, entry.level, func.count(entry.id))
        .where(entry.workspace_id == workspace_id, entry.service.in_(list(names)),
               entry.timestamp >= window.start, entry.timestamp <= window.end)
        .group_by(entry.service, entry.level)
    ).all()
    health: dict = {}
    for service, level, n in rows:
        bad, ok = health.get(service, (0, 0))
        if (level or "").upper() in WARN_AND_ABOVE:
            bad += n
        else:
            ok += n
        health[service] = (bad, ok)
    return health


def _assess(db, workspace_id: int, result: Result, groups: Optional[dict] = None) -> dict:
    """
    Parts a person can read, kept apart by what they claim:
      observations   counted from the logs
      explanations   hypotheses with the items that support them and how strongly
                     (relative to each other, never a probability), what conflicts
                     with them, and what to check
      conflicts      evidence that does not fit, including a component named in
                     the evidence that logged nothing wrong in the period
      notices        warnings about the future or deprecations (not failures)
    It does not pick a cause.
    """
    items, window = result.items, result.window
    observations = []
    for number, item in enumerate(items[:3], 1):
        where = f" in {', '.join(item['services'][:3])}" if item["services"] else ""
        recent = f", {item['window_occurrences']:,} of them in the search window" if item["window_occurrences"] else ""
        shown = rag._guarded(item["message"], 90, rest_too=True)[0]
        observations.append(
            f"[{number}] {item['level']} \"{shown}\" was logged {item['occurrence_count']:,} "
            f"time{'s' if item['occurrence_count'] != 1 else ''}{recent}{where}.")

    entry = models.LogEntry
    if window.known:
        rows = db.execute(
            select(entry.level, func.count(entry.id))
            .where(entry.workspace_id == workspace_id, entry.timestamp >= window.start, entry.timestamp <= window.end,
                   entry.level.in_(WARN_AND_ABOVE))
            .group_by(entry.level)
        ).all()
        total = sum(n for _, n in rows)
        observations.append(f"In the search window the logs hold {total:,} warnings and errors in all, "
                            "most of them unrelated to this incident." if total
                            else "The logs hold no warnings or errors in the search window.")

    by_category: dict[str, list] = defaultdict(list)
    for number, item in enumerate(items, 1):
        if item.get("category"):
            by_category[item["category"]].append(number)
    totals = {name: item_support for name, item_support in (result.support or {}).items() if name in by_category}
    top = max(totals.values(), default=0.0)
    explanations = []
    for name, pattern, text, check in _EXPLANATIONS:
        support = by_category.get(name)
        if not support:
            continue
        live = [n for n in support if not window.known or items[n - 1]["window_occurrences"]]
        share = (totals.get(name, 0.0) / top) if top else 0.0
        services = sorted({s for n in support for s in items[n - 1]["services"]})
        explanations.append({
            "id": name, "explanation": text, "supported_by": support, "check": check,
            "services": services, "support": round(share, 2),
            "rival": bool(live) and share >= COMPETING_AT,
            "conflicts": [],
        })
    explanations.sort(key=lambda e: (-e["support"], e["id"]))

    # A component the evidence points at, that shows nothing wrong in the period.
    conflicts = []
    if window.known and explanations:
        referenced: dict[str, set] = defaultdict(set)   # service -> explanation ids that mention it
        known_services = _services_in(db, workspace_id)
        for e in explanations:
            for n in e["supported_by"]:
                classes = _component_classes(items[n - 1]["message"])
                for service in known_services:
                    if service in items[n - 1]["services"]:
                        continue
                    # The note says the evidence "mentions" the service, so the message must name it,
                    # not merely belong to the same kind of component (checkout and cart).
                    if (_component_classes(service.replace("-", " ").replace("_", " ")) & classes
                            and _names_service(service, items[n - 1]["message"])):
                        referenced[service].add(e["id"])
        health = _service_health(db, workspace_id, window, set(referenced))
        for service, ids in sorted(referenced.items()):
            bad, ok = health.get(service, (0, 0))
            if ok >= 5 and bad <= 2 and ok >= 5 * bad:   # working normally: a stray warning is background
                said = "no warnings or errors" if bad == 0 else f"only {bad} warning{'s' if bad != 1 else ''}"
                note = (f"The evidence mentions {service}, but {service} logged {said} in the search window "
                        f"alongside {ok:,} ordinary entries. That does not fit {service} being the source.")
                conflicts.append(note)
                for e in explanations:
                    if e["id"] in ids:
                        e["conflicts"].append(note)
                        e["support"] = round(e["support"] * 0.5, 2)
                        e["rival"] = False
        explanations.sort(key=lambda e: (-e["support"], e["id"]))
    rivals = [e for e in explanations if e["rival"]]
    if len(rivals) > 1:
        conflicts.append("More than one explanation fits the evidence about equally well. "
                         "The logs alone do not show which came first or which is the cause.")
    if window.known and result.mentioned_services:
        quiet = set(result.mentioned_services)
        # "Down" or "crashed" claims a failure; a slow query warning does not show it.
        levels = ("ERROR", "ERR", "FATAL", "CRITICAL") if result.claims_outage else WARN_AND_ABOVE
        rows = db.execute(
            select(entry.service).where(
                entry.workspace_id == workspace_id, entry.service.in_(result.mentioned_services),
                entry.level.in_(levels), entry.timestamp >= window.start, entry.timestamp <= window.end,
            ).distinct()
        ).all()
        quiet -= {service for (service,) in rows}
        for service in sorted(quiet):
            conflicts.append(f"The description names {service}, but it logged no {'errors' if result.claims_outage else 'warnings or errors'} in the search window. "
                             "The problem may be elsewhere, or the start time may be off.")

    notices = []
    for item in result.advisories:
        notices.append(f"\"{rag._guarded(item['message'], 80, rest_too=True)[0]}\" is a notice about something that will happen "
                       "or is deprecated. It is not a failure and does not explain a current outage.")

    steps = [e["check"] for e in rivals[:3]] or [e["check"] for e in explanations[:2]]
    if not steps and items:
        steps.append("Open the log file and read the lines around the first match.")
    return {
        "observations": observations,
        "explanations": [{k: v for k, v in e.items() if k != "id"} for e in explanations[:4]],
        "competing": len(rivals) > 1,
        "conflicts": conflicts,
        "notices": notices,
        "next_steps": steps,
    }


def _questions(result: Result, text_words: int, only_symptoms: bool, quiet_named: list) -> list[dict]:
    """Questions that would improve the result, about what a person can see (not the cause). All are optional."""
    asked = []
    if only_symptoms or text_words < 2:
        asked.append({"id": "what_happens", "question": "What exactly do you see? For example an error message, a page that does not load, or something that is slow.",
                      "why": "The description is short or general, so the matches rest on common wording."})
    if not result.window.known:
        asked.append({"id": "when", "question": "Roughly when did it start, or when did you first notice it?",
                      "why": "Without a time the logs cannot be narrowed to the period of the problem."})
    if not result.mentioned_services:
        asked.append({"id": "where", "question": "Which part is affected, for example checkout, login, reports or a particular service?",
                      "why": "No service or component was named."})
    for service in quiet_named:
        asked.append({"id": "named_quiet", "question": f"Are you sure {service} is affected, and is the time right? It logged nothing wrong in the period.",
                      "why": "The component named in the description shows no problem in the logs."})
    return asked[:3]


# 6. Putting it together


def _relation(group: dict, source: Optional[dict]) -> Optional[dict]:
    return group.get("relation")


def _item(group: dict, reps: list, signals: dict, score: float, terms: set, related_via: Optional[list],
          titles: dict, symptoms: Optional[dict] = None) -> dict:
    symptoms = symptoms or {}
    written = {t for t in terms if t not in symptoms}
    guessed = {t for t in terms if t in symptoms}
    first = reps[0] if reps else None
    message = rag.clean(first.message)[:MAX_MESSAGE_CHARS] if first else group["sample"]
    documents = sorted(group["documents"], key=lambda d: (-group["documents"][d], d))
    document_id = first.document_id if first else (documents[0] if documents else None)
    reasons = []
    if written:
        reasons.append("matches " + ", ".join(sorted(written)[:6]))
    if guessed:
        said = sorted({symptoms[t] for t in guessed})[:2]
        reasons.append("uses wording often seen with " + " / ".join(f"\"{w}\"" for w in said)
                       + " (" + ", ".join(sorted(guessed)[:4]) + "), a guess from how it was described")
    relation = group.get("relation")
    if relation:
        reasons.append(relation["basis"])
    if signals["temporal"] >= 0.5:
        reasons.append(f"{group['in_window']} of its {group['total']} occurrences fall in the search window")
    elif group["in_window"]:
        reasons.append(f"{group['in_window']} occurrences fall in the search window, but it also occurs outside it")
    if signals["novelty"]:
        reasons.append("first seen at the start of the search window")
    if signals["service"]:
        reasons.append("from a service named in the incident")
    if related_via:
        reasons.append("seen under the same request/trace id as " + ", ".join(related_via))
    if group.get("condition") == "advisory":
        reasons.append("a notice about the future or a deprecation, not a failure")
    if not reasons:
        reasons.append("in the search window" if group["in_window"] else "weak match")
    reasons = [r for r in reasons if r and r.strip()]
    return {
        "score": score,
        "signals": {name: round(value, 3) for name, value in signals.items()},
        "reasons": reasons,
        "message": message,
        "level": group["level"],
        "condition": group.get("condition"),
        "category": group.get("category"),
        "occurrence_count": group["total"],
        "window_occurrences": group["in_window"],
        "outside_window_occurrences": max(group["total"] - group["in_window"], 0) if group["in_window"] or group["total"] else 0,
        "first_timestamp": rag._iso(group["first_seen"]),
        "latest_timestamp": rag._iso(group["last_seen"]),
        "document_id": document_id,
        "document_title": titles.get(document_id),
        "also_in_documents": [d for d in documents if d != document_id],
        "matching_terms": sorted(written),
        "symptom_terms": sorted(guessed),
        "entry_id": first.id if first else group["entry_id"],
        "line_number": first.line_number if first else None,
        "services": sorted(service for service in group["services"] if service),
        "analysed": group["hash"] is not None,
        "template_hash": group["hash"],
        "related_via": related_via or [],
        "relationship": ({"kind": relation["kind"], "basis": relation["basis"]} if relation
                         else ({"kind": "observed", "basis": "same request/trace id"} if related_via else None)),
        "representatives": [
            {
                "entry_id": row.id,
                "timestamp": rag._iso(as_utc(row.timestamp)),
                "service": row.service,
                "document_id": row.document_id,
                "line_number": row.line_number,
                "message": rag.clean(row.message)[:MAX_MESSAGE_CHARS],
            }
            for row in reps
        ],
    }


def _expand(db, workspace_id, ranked: list[dict], groups: list[dict], window: Window, services_in_text: set) -> list[dict]:
    """
    Evidence that is not matched by the words of the report but is connected to
    evidence that is. A candidate is added only when ALL hold:
      - it is a failure or degradation, concentrated in the search window;
      - it began close to when the best-matching evidence began (onset);
      - the two are linked by what they say: its text names the component a
        seed comes from (it reads like an effect of it), or it comes from a
        component a seed's text names AND shares a topic or a word with the seed,
        or is itself an error.
    Closeness in time alone never qualifies it: unrelated failures often begin
    in the same minutes. Each addition carries the basis for the link, marked
    "inferred": it rests on wording, not on a shared request id.
    """
    if not window.known:
        return []
    seeds = [g for g in ranked[:6] if g.get("condition") in ("failure", "degradation") and g["text"] >= 0.25
             and g.get("first_in_window") and g["in_window"] >= MIN_SEED_OCCURRENCES][:4]
    if not seeds:
        return []
    onset = min(g["first_in_window"] for g in seeds)
    have = {_key(g) for g in ranked}
    seed_services = {s for g in seeds for s in g["services"] if s}
    seed_service_classes = _component_classes(" ".join(seed_services).replace("-", " ").replace("_", " "))
    seed_text = " ".join(g["sample"] for g in seeds)
    seed_message_classes = _component_classes(seed_text)
    seed_topics, seed_words = _topics(seed_text), _content_words(seed_text)

    pool = []
    for g in groups:
        if _key(g) in have or g.get("condition") not in ("failure", "degradation", "change"):
            continue
        if g["level"] not in WARN_AND_ABOVE and g["condition"] != "change":
            continue
        if g["in_window"] < 1 or g.get("wfirst") is None or _burst(g["matched"], g["in_window"], window) < EXPAND_BURST_MIN:
            continue
        if not (onset - ONSET_BEFORE <= g["wfirst"] <= onset + ONSET_AFTER):
            continue
        pool.append(g)
    pool.sort(key=lambda g: (-g["in_window"], g["entry_id"]))
    pool = pool[:EXPAND_PREFILTER]
    if not pool:
        return []
    _details(db, workspace_id, pool, window)

    chosen = []
    own = seed_service_classes
    outside = seed_message_classes - own   # components the seeds talk about, not their own
    for g in pool:
        text = g["sample"]
        severe = g["level"] in ("ERROR", "ERR", "FATAL", "CRITICAL")
        recurring = g["in_window"] >= MIN_SEED_OCCURRENCES
        g_services = {s for s in g["services"] if s}
        mentions = _component_classes(text) & own
        from_named = _component_classes(" ".join(g_services).replace("-", " ").replace("_", " ")) & outside
        shared = (_topics(text) & seed_topics) or (_content_words(text) & seed_words)
        offset = int(abs((g["wfirst"] - onset).total_seconds()) // 60)
        basis = kind = None
        if mentions and severe and onset - ONSET_BEFORE <= g["wfirst"] <= onset + timedelta(minutes=15):
            kind, basis = "inferred", (f"its text names {', '.join(sorted(mentions))}, the component of the best match, "
                                       f"and it began {offset} minutes from it (inferred from wording)")
        elif from_named and shared:
            kind, basis = "inferred", (f"it comes from {', '.join(sorted(g_services))}, which the best match's text names "
                                       f"({', '.join(sorted(from_named))}), and it describes the same kind of problem (inferred from wording)")
        elif recurring and g_services & seed_services:
            kind, basis = "co-occurring", (f"it is failing in {', '.join(sorted(g_services & seed_services))}, the same service as the best "
                                           f"match, and began {offset} minutes from it; being at the same time and place does not show they are related")
        if basis:
            g["relation"] = {"kind": kind, "basis": basis}
            chosen.append(g)
    chosen.sort(key=lambda g: (-g["in_window"], g["entry_id"]))
    return chosen[:MAX_EXPANDED]


def _primary(group: dict) -> tuple:
    services = sorted(s for s in group.get("services", {}) if s)
    return (group.get("category"), services[0] if services else None)


def _diversify(ranked: list[dict], top_k: int) -> list[dict]:
    """
    The first top_k items, where each further item from the same service and the
    same kind of problem as items already chosen counts for DIVERSITY_STEP less.
    Only reorders candidates that already qualified: nothing unrelated is added to
    cover another service, and fewer than top_k are returned when fewer qualify.
    """
    chosen: list[dict] = []
    left = list(ranked)
    while left and len(chosen) < top_k:
        def value(group):
            same = sum(1 for c in chosen if _primary(c) == _primary(group))
            return group["final"] * (DIVERSITY_STEP ** same)
        best = max(left, key=lambda g: (value(g), -g["entry_id"]))
        chosen.append(best)
        left.remove(best)
    return chosen


def investigate(db: Session, incident: models.Incident, query: str = "", top_k: int = rag.MAX_LOG_PATTERNS) -> Result:
    """The investigation, with personal data in everything it returns replaced by workspace-keyed pseudonyms."""
    result = _investigate(db, incident, query, top_k)
    ws = incident.workspace_id
    result.items = pseudonyms.mask_structure(result.items, ws)
    result.assessment = pseudonyms.mask_structure(result.assessment, ws)
    result.notices = pseudonyms.mask_structure(result.notices, ws)
    result.missing = pseudonyms.mask_structure(result.missing, ws)
    result.questions = pseudonyms.mask_structure(result.questions, ws)
    return result


def _investigate(db: Session, incident: models.Incident, query: str = "", top_k: int = rag.MAX_LOG_PATTERNS) -> Result:
    workspace_id = incident.workspace_id
    text = " ".join(part for part in (query, incident.title, incident.description) if part)
    terms = [t for t in rag.search_terms(query, incident.title, incident.description) if t not in GENERIC_WORDS]
    written = set(terms)
    guesses = {word: said for word, said in expand_symptoms(rag.clean(text)).items() if word not in written}
    terms = terms + list(guesses)
    boost = {word: SYMPTOM_WEIGHT for word in guesses}
    window = _window_for(incident, rag.clean(text))
    services = _services_in(db, workspace_id)
    mentioned = _mentioned(services, rag.clean(text))

    result = Result(window=window, mentioned_services=mentioned, terms=terms)
    result.claims_outage = bool(_OUTAGE.search(text))
    if not services and not terms:
        result.missing.append("This workspace has no log entries with a service name, and the description has no searchable words.")
    if not window.known:
        result.missing.append("No start time is known, so the evidence could not be narrowed to a time period. "
                              "Add when the problem started to improve the results.")
    if not mentioned:
        result.missing.append("No service was named. Say which service or system is affected to improve the results.")
    if len(written) < 2:
        result.missing.append("The description has few concrete words (errors, components, symptoms) to search for.")
    reported = as_utc(incident.started_at)
    result.timeline = {
        "reported_start": rag._iso(reported),
        "search_window": window.describe(),
        "earliest_relevant_event": None,
        "inferred_onset": None,
        "history_outside_window": 0,
        "note": "The reported start is what the person said. The search window is a guess around it. "
                "The earliest relevant event and the inferred onset come from the logs and are not the recorded start.",
    }

    if window.known:
        low, high = db.execute(select(func.min(models.LogEntry.timestamp), func.max(models.LogEntry.timestamp))
                               .where(models.LogEntry.workspace_id == workspace_id)).one()
        low, high = as_utc(low), as_utc(high)
        if low and high:
            window.span_hours = max((high - low).total_seconds() / 3600, 0.0)
    groups, truncated = _scan(db, workspace_id, terms, window, mentioned)
    result.scanned = {"groups": len(groups), "truncated": truncated}
    if truncated:
        result.missing.append(f"More than {MAX_GROUPS_SCANNED} distinct kinds of message matched; only the most recent were examined.")

    # Text addressed to an AI assistant is a security finding, not evidence: it takes no part in ranking.
    flagged = [g for g in groups if safety.looks_like_instruction(g["sample"])]
    if flagged:
        groups = [g for g in groups if g not in flagged]
        result.notices = _notices(db, workspace_id, flagged)
    if not groups:
        result.strength = "none"
        result.missing.append("No log entry matched the incident's words, services or time.")
        result.questions = _questions(result, len(written), False, [])
        return result

    for group in groups:
        group["condition"] = condition_of(group["sample"], group["level"])
    symptoms = guesses
    _text_scores(groups, terms, boost)
    _semantic_scores(workspace_id, groups, rag.clean(text), result)
    for group in groups:
        group["pre"] = _score(_signals(group, group, window, False, False))
    # Candidates must match the words (or their symptom wording) and be a failure, a slowdown or a notice.
    # Ordinary activity qualifies only when the report quotes it closely ("warmup finished in 5120 ms").
    qualifying = [g for g in groups if g["text"] >= TEXT_MIN and (g["condition"] != "normal" or g.get("lex", 0) >= QUOTED_AT)]
    pool = sorted(qualifying, key=lambda g: (-g["pre"], -g["matched"], g["entry_id"]))[:POOL]
    kept_fallback = 0
    detailed = []
    for group in pool:
        if group["hash"] is None:
            kept_fallback += 1
            if kept_fallback > MAX_FALLBACK_DETAILED:
                continue
        detailed.append(group)
    _details(db, workspace_id, detailed, window)

    wanted = set(mentioned)
    for group in detailed:
        hit = bool(wanted and wanted.intersection(group["services"]))
        group["signals"] = _signals(group, group, window, hit, False)
        group["score"] = _score(group["signals"])
        if group["condition"] == "advisory":
            group["score"] = round(group["score"] * ADVISORY_FACTOR, 4)
    ranked = sorted(detailed, key=lambda g: (-g["score"], -g["total"], g["entry_id"]))
    ranked = [g for g in ranked if g["score"] >= MIN_ITEM_SCORE]
    # Once a window is known, something that does not stand out in it is history, not evidence of
    # this incident, unless the report quotes it closely (its words match strongly on their own).
    if window.known:
        ranked = [g for g in ranked if _burst(g["total"], g["in_window"], window) >= BURST_MIN or g["lex"] >= QUOTED_AT]
    # A notice is shown only if the report itself talks about it.
    advisories = [g for g in ranked if g["condition"] == "advisory"]
    ranked = [g for g in ranked if g["condition"] != "advisory" or g["text"] >= 0.3]

    # Evidence connected to the best matches without matching the words.
    expanded = _expand(db, workspace_id, ranked, groups, window, wanted)
    for group in expanded:
        hit = bool(wanted and wanted.intersection(group["services"]))
        group["signals"] = _signals(group, group, window, hit, True)
        group["score"] = _score(group["signals"])
        group["terms"] = _match(group["sample"], terms)
        ranked.append(group)

    # Assemble evidence into explanations and rank items by how strongly their explanation is supported.
    result.support = _support(ranked[:POOL])
    for group in ranked:
        share = group.get("support_share")
        group["final"] = group["score"] * ((SUPPORT_FLOOR + (1 - SUPPORT_FLOOR) * share) if share is not None
                                            else (0.9 if group["condition"] != "advisory" else 1.0))
    ranked.sort(key=lambda g: (-g["final"], -g["total"], g["entry_id"]))
    head = ranked[:top_k + MAX_RELATED_ITEMS]
    titles = {}
    reps = _representatives(db, workspace_id, head, window, wanted)

    related_by_group: dict[tuple, list] = defaultdict(list)
    extra: dict[tuple, dict] = {}
    chains = _related_groups(db, workspace_id, {k: r for k, r in reps.items() if k in {_key(g) for g in ranked[:top_k]}}, window)
    if chains:
        by_key = {_key(g): g for g in ranked}
        owner = {}
        for g in ranked[:top_k]:
            for row in reps.get(_key(g), []):
                if row.correlation_id:
                    owner.setdefault(row.correlation_id, g)
        for cid, rows in chains.items():
            source = owner.get(cid)
            for row in rows:
                other_key = (row.template_hash, row.message if row.template_hash is None else None, (row.level or "UNKNOWN").upper())
                if source is not None and other_key == _key(source):
                    continue
                if safety.looks_like_instruction(row.message or ""):
                    continue
                label = rag.shorten(rag.clean(source["sample"]), 60) if source else "another entry"
                if other_key in by_key:
                    if label not in related_by_group[other_key]:
                        related_by_group[other_key].append(label)
                elif len(extra) < MAX_RELATED_ITEMS and other_key not in extra:
                    sample = rag.clean(row.message)[:MAX_MESSAGE_CHARS]
                    level = other_key[2]
                    condition = condition_of(sample, level)
                    if condition in ("normal", "advisory"):
                        continue   # ordinary lines under the same request id say nothing
                    extra[other_key] = {"hash": row.template_hash, "fallback": row.message if row.template_hash is None else None,
                                        "level": level, "matched": 1, "first": as_utc(row.timestamp),
                                        "last": as_utc(row.timestamp), "entry_id": row.id, "wfirst": None,
                                        "sample": sample, "text": 0.0, "terms": set(), "condition": condition}
                    related_by_group[other_key].append(label)
    if extra:
        added = list(extra.values())
        for group in added:
            group["terms"] = _match(group["sample"], terms)
        _details(db, workspace_id, added, window)
        for group in added:
            hit = bool(wanted and wanted.intersection(group["services"]))
            group["signals"] = _signals(group, group, window, hit, True)
            group["score"] = _score(group["signals"])
            group["final"] = group["score"] * 0.9
            ranked.append(group)
        reps.update(_representatives(db, workspace_id, added, window, wanted))
    for group in ranked:
        if related_by_group.get(_key(group)) and not group["signals"]["related"]:
            group["signals"]["related"] = 1.0
            group["score"] = _score(group["signals"])
            group["final"] = group["score"] * (group["final"] / group["score"] if group["score"] else 1.0)

    ranked.sort(key=lambda g: (-g["final"], -g["total"], g["entry_id"]))
    final = _diversify(ranked, top_k)

    document_ids = {d for g in final for d in g["documents"]} | {r.document_id for g in final for r in reps.get(_key(g), [])}
    if document_ids:
        titles = dict(db.execute(
            select(models.Document.id, models.Document.title)
            .where(models.Document.workspace_id == workspace_id, models.Document.id.in_(document_ids))
        ).all())
        titles = {key: rag.one_line(value, rag.MAX_SOURCE_NAME_CHARS) for key, value in titles.items()}

    for group in final:
        key = _key(group)
        result.items.append(_item(group, reps.get(key, []), group["signals"], group["score"], group["terms"],
                                  related_by_group.get(key), titles, symptoms))
    result.advisories = [
        {"message": g["sample"]} for g in advisories if g["text"] < 0.3 and g["in_window"]
    ][:2] if window.known else []

    only_symptoms = bool(result.items and symptoms and not any(item["matching_terms"] for item in result.items))
    if only_symptoms:
        result.missing.append("The description is general, so these matches rest on wording typically used for such "
                              "symptoms. Say what you see (the error text, which page or action, who is affected) to narrow it.")

    best = result.items[0]["score"] if result.items else 0.0
    result.strength = "strong" if best >= STRONG_AT else "partial" if best >= PARTIAL_AT else "none"
    if result.strength == "none":
        result.items = []
        result.missing.append("Nothing in the logs matched the incident well enough to show.")
    elif result.strength == "partial":
        result.missing.append("The matches are partial. Treat them as leads to check, not as findings.")
    if any(not item["analysed"] for item in result.items):
        result.missing.append("Some entries were stored before message grouping existed, so their repeat counts are exact-message counts.")

    if result.items:
        result.assessment = _assess(db, workspace_id, result)
    quiet = [c.split("names ")[1].split(",")[0] for c in result.assessment.get("conflicts", []) if c.startswith("The description names")]
    result.questions = _questions(result, len(written), only_symptoms, quiet)

    seen: dict[str, int] = defaultdict(int)
    for group in final:
        if group["signals"]["temporal"] or not window.known:
            for service, n in group["services"].items():
                if service:
                    seen[service] += n
    result.affected_services = [{"service": s, "entries": n} for s, n in sorted(seen.items(), key=lambda kv: (-kv[1], kv[0]))[:5]]
    live = [g for g in final if g.get("condition") in ("failure", "degradation")]
    onsets = [g["first_in_window"] for g in live if g.get("first_in_window") and g["signals"]["novelty"]]
    result.observed_start = rag._iso(min(onsets)) if onsets else None
    result.timeline.update(
        earliest_relevant_event=rag._iso(min((g["first_seen"] for g in live if g.get("first_seen")), default=None)),
        inferred_onset=result.observed_start,
        history_outside_window=sum(max(g["total"] - g["in_window"], 0) for g in final) if window.known else 0,
    )
    return result
