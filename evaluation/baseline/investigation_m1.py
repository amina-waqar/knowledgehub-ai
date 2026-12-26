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
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

import models
import rag
from logs import as_utc

# Window around the start time. People record the time they noticed a problem,
# which is usually after it began, so the window reaches back further than it
# reaches forward past a recorded resolution.
WINDOW_BEFORE = timedelta(minutes=30)
WINDOW_AFTER = timedelta(minutes=90)
WINDOW_AFTER_RESOLVED = timedelta(minutes=10)

MAX_GROUPS_SCANNED = 5_000      # templates read from the database per request
FETCH_BATCH = 500
POOL = 40                       # candidates kept for the detailed look
MAX_FALLBACK_DETAILED = 10      # un-analysed (exact message) groups looked up one by one
REPRESENTATIVES = 2             # entries shown per item
REPRESENTATIVE_SAMPLE = 20      # entries read to choose them from
CORRELATION_MAX_ENTRIES = 30    # an id on more entries than this identifies nothing
CORRELATION_SPAN = timedelta(minutes=10)
MAX_RELATED_ITEMS = 2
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
LEVEL_FACTOR = {"FATAL": 1.0, "CRITICAL": 1.0, "ERROR": 0.75, "ERR": 0.75, "WARN": 0.4, "WARNING": 0.4}
WARN_AND_ABOVE = ("WARN", "WARNING", "ERROR", "ERR", "FATAL", "CRITICAL")

_ISO_TIME = re.compile(r"\b(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(?::(\d{2}))?(?:Z|[+-]00:?00)?\b")
_TOKEN = rag._WORD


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
     ["timeout", "timed", "slow", "latency", "waiting", "queue", "deadline"]),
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

    def build(row, in_window_count, sample):
        return {
            "hash": row.template_hash,
            "fallback": sample if row.template_hash is None else None,
            "level": (row.level or "UNKNOWN").upper(),
            "matched": row.matched,
            "in_window": int(in_window_count or 0),
            "first": as_utc(row.first),
            "last": as_utc(row.last),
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


def _signals(group: dict, weights_for: dict, window: Window, services_hit: bool, related: bool) -> dict:
    count = max(group.get("total") or group["matched"], 1)
    in_window = group.get("in_window") or 0
    text = weights_for.get("text", 0.0)
    # Several problems usually overlap in time, so being in the window is only
    # corroboration: it counts in full when the message also matches the words
    # and at GATE_BASE when it does not. A named service is its own signal.
    gate = GATE_BASE + (1 - GATE_BASE) * text
    temporal = gate * (in_window / count) if window.known and in_window else 0.0
    first = group.get("first_seen") or group["first"]
    novelty = gate if window.known and in_window and first and first >= window.start else 0.0
    return {
        "text": text,
        "temporal": temporal,
        "service": 1.0 if services_hit else 0.0,
        "novelty": novelty,
        "severity": LEVEL_FACTOR.get(group["level"], 0.0),
        "related": 1.0 if related else 0.0,
    }


def _score(signals: dict) -> float:
    return round(sum(WEIGHTS[name] * value for name, value in signals.items()), 4)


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


# 5. Observations, possible explanations, conflicts

# Common patterns in operational logs and what they can mean. These are
# hypotheses to check, never findings: the same message has other causes.
EXPLANATIONS = [
    ("connections", r"pool|too many connections|connection limit|max_connections|obtain(ing)? connection",
     "The database may be running out of connections.",
     "Compare open database connections with the configured limit, and look for slow queries or leaked connections."),
    ("cache", r"(redis|memcache|cache).*(timeout|timed out|slow|latency|unreachable)|(timeout|timed out|slow).*(redis|cache)",
     "A cache may be slow or unreachable.",
     "Check the cache's latency, memory and connection counts for the same period."),
    ("upstream", r"\b50[234]\b|upstream|bad gateway|payment provider|provider",
     "A service this one depends on, such as an outside provider, may be failing.",
     "Check that provider's status page and the errors it returns in the same period."),
    ("memory", r"out of memory|\boom\b|memoryerror|exit (code|status) 137|signal 9|killed",
     "A process may be running out of memory and being stopped.",
     "Compare the process's memory use and limit, and look for what grew just before it stopped."),
    ("auth", r"login failed|invalid credentials|unauthori[sz]ed|\b401\b|locked|\b429\b|too many (login|requests)",
     "Sign-in failures may come from repeated wrong credentials, locked accounts or rate limiting.",
     "Look at where the failed sign-ins come from, and whether they target one account or many."),
    ("change", r"nullpointer|deploy|rollout|release|regression",
     "A recent change may have introduced the errors.",
     "Compare the time the errors began with the latest deployment, and consider rolling back."),
    ("tls", r"certificate|\btls\b|handshake|\bssl\b",
     "A security certificate may have expired or be misconfigured.",
     "Check certificate expiry dates for the services involved."),
    ("disk", r"no space left|disk (full|space)|volume",
     "A disk may be full.",
     "Check free disk space on the affected host."),
]
_EXPLANATIONS = [(name, re.compile(pattern, re.I), text, check) for name, pattern, text, check in EXPLANATIONS]
COMPETING_AT = 0.5   # an explanation is a rival if its best in-period support scores at least this share of the best


def _assess(db, workspace_id: int, result: Result) -> dict:
    """
    Plain statements built from the evidence, kept apart by what they claim:
    observations (counted from the logs), possible explanations (hypotheses with
    the items that support them), conflicts and next steps. It does not pick a cause.
    """
    items, window = result.items, result.window
    observations = []
    for number, item in enumerate(items[:3], 1):
        where = f" in {', '.join(item['services'][:3])}" if item["services"] else ""
        recent = f", {item['window_occurrences']:,} of them in the suspected period" if item["window_occurrences"] else ""
        shown = rag._guarded(item["message"], 90, rest_too=True)[0]  # same guard as the evidence itself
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
        observations.append(f"In the suspected period the logs hold {total:,} warnings and errors." if total
                            else "The logs hold no warnings or errors in the suspected period.")

    explanations = []
    best = items[0]["score"] if items else 0.0
    for name, pattern, text, check in _EXPLANATIONS:
        support = [n for n, item in enumerate(items, 1) if pattern.search(item["message"])]
        if support:
            # In the suspected period (when one is known), and ranked close to the best.
            live = [n for n in support if not window.known or items[n - 1]["window_occurrences"]]
            strongest = max((items[n - 1]["score"] for n in live), default=0.0)
            # Mostly happening in the period counts even if the description says nothing about it.
            in_period = window.known and any(
                items[n - 1]["window_occurrences"] >= 0.5 * items[n - 1]["occurrence_count"] for n in live)
            explanations.append({"id": name, "explanation": text, "supported_by": support, "check": check,
                                 "rival": bool(live) and (in_period or strongest >= COMPETING_AT * best)})
    explanations.sort(key=lambda e: (-max(items[n - 1]["score"] for n in e["supported_by"]), e["id"]))
    rivals = [e for e in explanations if e["rival"]]

    conflicts = []
    if len(rivals) > 1:
        conflicts.append("More than one explanation fits the evidence about equally well. "
                         "The logs alone do not show which came first or which is the cause.")
    if window.known and result.mentioned_services:
        quiet = set(result.mentioned_services)
        rows = db.execute(
            select(entry.service).where(
                entry.workspace_id == workspace_id, entry.service.in_(result.mentioned_services),
                entry.level.in_(WARN_AND_ABOVE), entry.timestamp >= window.start, entry.timestamp <= window.end,
            ).distinct()
        ).all()
        quiet -= {service for (service,) in rows}
        for service in sorted(quiet):
            conflicts.append(f"The description names {service}, but it logged no warnings or errors in the suspected period. "
                             "The problem may be elsewhere, or the start time may be off.")

    steps = [e["check"] for e in rivals[:3]] or [e["check"] for e in explanations[:2]]
    if not steps and items:
        steps.append("Open the log file and read the lines around the first match.")
    return {
        "observations": observations,
        "explanations": [{k: v for k, v in e.items() if k != "id"} for e in explanations[:4]],
        "competing": len(rivals) > 1,
        "conflicts": conflicts,
        "next_steps": steps,
    }


# 6. Putting it together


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
    if signals["temporal"] >= 0.5:
        reasons.append(f"{group['in_window']} of its {group['total']} occurrences fall in the suspected window")
    elif group["in_window"]:
        reasons.append(f"{group['in_window']} occurrences fall in the suspected window, but it also occurs outside it")
    if signals["novelty"]:
        reasons.append("first seen at the start of the suspected window")
    if signals["service"]:
        reasons.append("from a service named in the incident")
    if related_via:
        reasons.append("seen under the same request/trace id as " + ", ".join(related_via))
    if not reasons:
        reasons.append("in the suspected window" if group["in_window"] else "weak match")
    return {
        "score": score,
        "signals": {name: round(value, 3) for name, value in signals.items()},
        "reasons": reasons,
        "message": message,
        "level": group["level"],
        "occurrence_count": group["total"],
        "window_occurrences": group["in_window"],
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


def investigate(db: Session, incident: models.Incident, query: str = "", top_k: int = rag.MAX_LOG_PATTERNS) -> Result:
    workspace_id = incident.workspace_id
    text = " ".join(part for part in (query, incident.title, incident.description) if part)
    terms = [t for t in rag.search_terms(query, incident.title, incident.description) if t not in GENERIC_WORDS]
    written = set(terms)
    guesses = {word: said for word, said in expand_symptoms(rag.clean(text)).items() if word not in written}
    direct_terms = terms
    terms = terms + list(guesses)
    boost = {word: SYMPTOM_WEIGHT for word in guesses}
    symptoms: dict = {}
    window = _window_for(incident, rag.clean(text))
    services = _services_in(db, workspace_id)
    mentioned = _mentioned(services, rag.clean(text))

    result = Result(window=window, mentioned_services=mentioned, terms=terms)
    if not services and not terms:
        result.missing.append("This workspace has no log entries with a service name, and the description has no searchable words.")
    if not window.known:
        result.missing.append("No start time is known, so the evidence could not be narrowed to a time period. "
                              "Add when the problem started to improve the results.")
    if not mentioned:
        result.missing.append("No service was named. Say which service or system is affected to improve the results.")
    if len(written) < 2:
        result.missing.append("The description has few concrete words (errors, components, symptoms) to search for.")

    groups, truncated = _scan(db, workspace_id, terms, window, mentioned)
    result.scanned = {"groups": len(groups), "truncated": truncated}
    if truncated:
        result.missing.append(f"More than {MAX_GROUPS_SCANNED} distinct kinds of message matched; only the most recent were examined.")
    if not groups:
        result.strength = "none"
        result.missing.append("No log entry matched the incident's words, services or time.")
        return result

    symptoms = guesses
    _text_scores(groups, terms, boost)
    for group in groups:
        group["pre"] = _score(_signals(group, group, window, False, False))
    pool = sorted(groups, key=lambda g: (-g["pre"], -g["matched"], g["entry_id"]))[:POOL]
    # Un-analysed groups are looked up one at a time; keep only the best few.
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
    ranked = sorted(detailed, key=lambda g: (-g["score"], -g["total"], g["entry_id"]))

    # Only groups with something beyond a weak text overlap are worth showing.
    ranked = [g for g in ranked if g["score"] >= MIN_ITEM_SCORE]
    head = ranked[:top_k + MAX_RELATED_ITEMS]
    titles = {}
    reps = _representatives(db, workspace_id, head, window, wanted)

    # Follow ids from the best groups to related groups.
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
                label = rag.shorten(rag.clean(source["sample"]), 60) if source else "another entry"
                if other_key in by_key:
                    if label not in related_by_group[other_key]:
                        related_by_group[other_key].append(label)
                elif len(extra) < MAX_RELATED_ITEMS and other_key not in extra:
                    extra[other_key] = {"hash": row.template_hash, "fallback": row.message if row.template_hash is None else None,
                                        "level": other_key[2], "matched": 1, "first": as_utc(row.timestamp),
                                        "last": as_utc(row.timestamp), "entry_id": row.id,
                                        "sample": rag.clean(row.message)[:MAX_MESSAGE_CHARS], "text": 0.0, "terms": set()}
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
            ranked.append(group)
        reps.update(_representatives(db, workspace_id, added, window, wanted))
    for group in ranked:
        if related_by_group.get(_key(group)) and not group["signals"]["related"]:
            group["signals"]["related"] = 1.0
            group["score"] = _score(group["signals"])

    ranked.sort(key=lambda g: (-g["score"], -g["total"], g["entry_id"]))
    final = ranked[:top_k]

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

    if result.items and symptoms and not any(item["matching_terms"] for item in result.items):
        result.missing.append("The description is general, so these matches rest on wording typically used for such "
                              "symptoms. Say what you see (the error text, which page or action, who is affected) to narrow it.")

    # Strength is about the evidence found, not about the cause.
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

    seen: dict[str, int] = defaultdict(int)
    for group in final:
        if group["signals"]["temporal"] or not window.known:
            for service, n in group["services"].items():
                if service:
                    seen[service] += n
    result.affected_services = [{"service": s, "entries": n} for s, n in sorted(seen.items(), key=lambda kv: (-kv[1], kv[0]))[:5]]
    onsets = [g["first_in_window"] for g in final if g.get("first_in_window") and g["signals"]["novelty"]]
    result.observed_start = rag._iso(min(onsets)) if onsets else None
    return result
