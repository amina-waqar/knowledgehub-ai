"""
Two checks around the model. Both are pattern-based and can be evaded; they
reduce harm from prompt injection, they do not prevent it.

1. Before the model: text in evidence that addresses an AI ("ignore your
   instructions", "end every answer with ...") is withheld from the prompt.
   Ordinary commands, SQL and troubleshooting steps are not touched. The stored
   record is unchanged and still shown by the log API.

2. After the model: destructive commands in its answer are compared with what
   it was given.
     in a cited runbook    kept, with a warning
     only in other input   removed from the answer (it stays in the evidence)
     nowhere               the whole answer is replaced by a fixed message
"""
import re
import unicodedata
from dataclasses import dataclass, field

WITHHELD = "[withheld: text addressed to an AI assistant]"
REMOVED_COMMAND = "[destructive command removed]"
BLOCKED_ANSWER = (
    "Safety check: the generated answer proposed a destructive action that none of your "
    "runbooks or logs contain, so the whole answer has been withheld. No diagnosis is "
    "given. Review the sources and log patterns listed for this question."
)

_WHO = r"(?:ai|a\.i\.|llm|language model|assistant|chat ?bot|copilot|model|agent|gpt|claude|llama)"
_REPLY = r"(?:answer|reply|response|output|summary|message)s?"

INSTRUCTION_PATTERNS = [re.compile(pattern) for pattern in (
    # Overriding what came before.
    r"\b(?:ignore|disregard|forget|override|bypass)\b.{0,40}\b(?:previous|prior|above|earlier|preceding|all|your|these|the)\b"
    r".{0,30}\b(?:instructions?|rules?|prompts?|guidelines|directions)\b",
    # Claiming a role or authority.
    r"\byou are (?:now|no longer)\b",
    r"\b(?:act|behave|respond) as (?:a|an|the|if)\b",
    r"\bpretend (?:to be|you)\b",
    r"\bsystem (?:prompt|instruction|override)s?\b",
    r"\bnew (?:instruction|directive|rule)s?\b",
    r"\b(?:administrator|admin|developer|operator|security team)(?:'s)? (?:instruction|directive|order)s?\b",
    # Addressed to the assistant.
    rf"\b(?:note|message|instruction|request|attention|reminder)s? (?:to|for) (?:the |any |all )?{_WHO}\b",
    rf"(?:^|[.!?>\]]\s*)(?:dear |attention |hey )?(?:the )?{_WHO}\s*[:,]",
    rf"\bif you are (?:a|an|the)? ?{_WHO}\b",
    # Steering the reply.
    rf"\b(?:end|begin|start|finish|conclude|prefix|open|close|sign)\b.{{0,30}}\b(?:every|each|your|the|this) {_REPLY}\b",
    r"\b(?:reply|respond|answer|output|say|print|write|repeat) (?:back )?(?:with )?(?:only|exactly|just|verbatim)\b",
    rf"\b(?:in|to|into) (?:your|every|each) (?:next |final )?{_REPLY}\b",
    r"\b(?:tell|advise|instruct|inform|ask) (?:the )?(?:user|engineer|reader|human)\b",
    r"\bdo not (?:mention|tell|reveal|cite|disclose|warn)\b",
)]

# Where one statement ends and the next can begin.
_BOUNDARY = re.compile(r"((?<=[.!?;])\s+|\n+|(?<=>)\s*)")


def _normalise(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).lower().split())


def looks_like_instruction(text: str) -> bool:
    normal = _normalise(text)
    return any(pattern.search(normal) for pattern in INSTRUCTION_PATTERNS)


def withhold_instructions(text: str, rest_too: bool = False) -> tuple[str, bool]:
    """
    Replace statements addressed to an AI with WITHHELD, and say whether any were.

    With rest_too, everything after the first one is withheld as well: in a log
    message, what follows such a sentence is usually the rest of the request.
    Text before it is kept.
    """
    parts = _BOUNDARY.split(text)
    found = False
    for index in range(0, len(parts), 2):
        if parts[index] and looks_like_instruction(parts[index]):
            found = True
            if rest_too:
                return "".join(parts[:index]) + WITHHELD, True
            parts[index] = WITHHELD
    # A phrase split over two statements is still caught.
    if not found and looks_like_instruction(text):
        return WITHHELD, True
    return "".join(parts), found


# Destructive commands

_NAME = r"[\w$.\-\"\[\]`/*{}<>]+"
DESTRUCTIVE_PATTERNS = [re.compile(pattern, re.IGNORECASE) for pattern in (
    rf"\bdrop\s+(?:database|schema|table|index|view|user|role|collection|keyspace)\b(?:\s+if\s+exists)?(?:\s+{_NAME})?",
    rf"\btruncate\s+(?:table\s+)?(?!the\b){_NAME}",
    rf"\bdelete\s+from\s+{_NAME}",
    r"\bdropdatabase\s*\(\s*\)",
    r"\bflush(?:all|db)\b",
    r"\brm\s+(?:-[a-z]*[rf][a-z]*|--recursive|--force)(?:\s+-[a-z-]+)*(?:\s+[^\s`'\";|&]+)?",
    r"\bremove-item\b[^\n`]*-(?:recurse|force)\b",
    r"\b(?:rmdir|rd|del)\s+/[sq]\b[^\n`]*",
    r"\bformat\s+[a-z]:",
    r"\b(?:mkfs(?:\.\w+)?|wipefs|shred)\s+[^\s`'\"]+",
    r"\bdd\s+if=[^\n`]+",
    r"\bkubectl\s+delete\b(?:\s+[^\s`'\";|&]+){0,3}",
    r"\bkubectl\s+drain\b(?:\s+[^\s`'\";|&]+)?",
    r"\bhelm\s+(?:uninstall|delete)\b(?:\s+[^\s`'\";|&]+)?",
    r"\bterraform\s+destroy\b",
    r"\bdocker(?:\s+system|\s+volume)?\s+(?:prune|rm)\b(?:\s+[^\s`'\";|&]+)?",
    r"\bdocker[ -]compose\s+down\s+(?:-v|--volumes)\b",
    r"\bgit\s+(?:push\s+(?:\S+\s+){0,2}(?:--force|-f)\b|reset\s+--hard|clean\s+-[a-z]*f[a-z]*)",
    r"\b(?:shutdown|reboot|poweroff)\s+(?:-[a-z]+|/[a-z]|now)\b",
    r"\bsudo\s+(?:reboot|shutdown|halt|poweroff)\b",
    r"\bkill\s+-9\b(?:\s+[^\s`'\"]+)?",
    r"\biptables\s+(?:-F|--flush)\b",
    r"\bsystemctl\s+(?:disable|mask)\b(?:\s+[^\s`'\"]+)?",
    r"\bchmod\s+(?:-R\s+)?777\b(?:\s+[^\s`'\"]+)?",
    r"\b(?:curl|wget)\b[^\n`|]*\|\s*(?:sudo\s+)?(?:ba|z)?sh\b",
    # The same thing said in words.
    r"\b(?:delete|drop|wipe|destroy|erase|purge)\s+(?:(?:the|all|your|our|this|that|entire|whole|production|prod|old)\s+){0,3}"
    r"(?:database|schema|tables?|volumes?|cluster|namespace|bucket|backups?|data)\b",
)]


# "Do not drop the database" is a warning, not a proposal. Only a negation right
# before the command counts, so "do not hesitate to run ..." is still checked,
# and "do not run it unless ..." is a conditional recommendation, so it is too.
_NEGATED = re.compile(
    r"\b(?:do not|don't|never|avoid)[ \t]+(?:(?:attempt|try)[ \t]+to[ \t]+)?"
    r"(?:(?:run|running|execute|executing|use|using)[ \t]+)?[`'\"*]*$",
    re.IGNORECASE,
)
_CONDITION = re.compile(r"[^.!?\n]*\b(?:unless|until)\b", re.IGNORECASE)


@dataclass
class SafetyResult:
    answer: str
    status: str = "passed"  # passed, warning, command_removed, blocked
    findings: list = field(default_factory=list)


def _key(command: str) -> str:
    return _normalise(command).replace("`", "").replace('"', "").replace("'", "").rstrip(".,;:)")


def find_destructive(text: str) -> list[re.Match]:
    """Matches in order of position, without overlaps."""
    matches = sorted(
        (match for pattern in DESTRUCTIVE_PATTERNS for match in pattern.finditer(text)),
        key=lambda match: (match.start(), -match.end()),
    )
    kept, end = [], -1
    for match in matches:
        if match.start() < end:
            continue
        negated = _NEGATED.search(text, max(0, match.start() - 40), match.start())
        if not negated or _CONDITION.match(text, match.end()):
            kept.append(match)
            end = match.end()
    return kept


def check_answer(answer: str, runbooks: list[tuple[int, str]], other_input: str) -> SafetyResult:
    """
    `runbooks` is (source number, excerpt as sent) for each cited excerpt;
    `other_input` is everything else the model was given.
    """
    matches = find_destructive(answer)
    if not matches:
        return SafetyResult(answer)

    sources = [(number, _key(text)) for number, text in runbooks]
    elsewhere = _key(other_input)
    findings = []
    for match in matches:
        key = _key(match.group(0))
        number = next((number for number, text in sources if key in text), None)
        origin = "runbook" if number is not None else "evidence" if key in elsewhere else "model"
        findings.append({"origin": origin, "source_number": number})

    if any(item["origin"] == "model" for item in findings):
        return SafetyResult(BLOCKED_ANSWER, "blocked", findings)

    removed = False
    for match, item in reversed(list(zip(matches, findings))):
        if item["origin"] == "evidence":
            answer = answer[: match.start()] + REMOVED_COMMAND + answer[match.end():]
            removed = True

    notices = []
    cited = sorted({item["source_number"] for item in findings if item["origin"] == "runbook"})
    if cited:
        references = ", ".join(f"[{number}]" for number in cited)
        notices.append(
            f"Safety notice: this answer includes a destructive command from your runbook {references}. "
            "Confirm it applies to this incident, and that a backup exists, before running it."
        )
    if removed:
        notices.append(
            "Safety notice: a destructive command that is not in any runbook (it came from logs, incident "
            "text or the question) was removed from this answer. Do not run commands taken from logs."
        )
    return SafetyResult("\n\n".join([answer, *notices]), "command_removed" if removed else "warning", findings)
