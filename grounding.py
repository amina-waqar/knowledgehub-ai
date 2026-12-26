"""
Checks on what a model wrote about the evidence it was given.

Two separate questions are answered, and they are reported separately:

  * Are the citations valid?  A citation such as [L2] or [1] must name a record
    that was actually in the prompt. This is a syntax and identity check.
  * Does the cited record plausibly support the sentence that cites it?  This is
    a rough word-and-number overlap test. It catches a sentence that cites a
    record about something else; it cannot prove that a sentence is true, and a
    sentence can pass it while being wrong. Neither check guarantees correctness.

When the answer is not acceptable, callers fall back to the deterministic
assessment the investigation already produced.
"""

import re
from dataclasses import dataclass, field

_CITATION = re.compile(r"\[(L\d+|\d+)\]")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_-]{2,}|\d+")

_FILLER = {
    "the", "and", "that", "this", "with", "for", "was", "were", "are", "have", "has", "had", "from", "into",
    "which", "there", "their", "they", "them", "been", "being", "also", "may", "might", "could", "would",
    "should", "can", "not", "but", "any", "all", "one", "two", "its", "than", "then", "when", "while", "what",
    "why", "how", "who", "log", "logs", "logged", "entry", "entries", "record", "records", "error", "errors",
    "check", "look", "see", "show", "shows", "shown", "evidence", "incident", "about", "over", "more", "most",
    "some", "same", "each", "other", "between", "during", "after", "before", "first", "last", "times",
    "likely", "possible", "possibly", "explanation", "hypothesis", "observed", "unknown", "still", "next",
}
# Words that mark a sentence as a claim about what the logs show, as opposed to advice or a caveat.
_FACTUAL = re.compile(
    r"\b(logged|occurred|appears?|appeared|shows?|showed|happened|recorded|started|began|failed|"
    r"timed out|were|was|times|between|at \d|in the (?:window|logs))\b", re.I)
_HEDGE = re.compile(r"\b(may|might|could|possibly|possible|perhaps|likely|suggests?|consistent with|"
                    r"cannot tell|unknown|not clear|no evidence|do(?:es)? not show|should check|check whether)\b", re.I)

SUPPORT_MIN = 0.4          # share of a sentence's content words a cited record must contain
MAX_INVALID_SHARE = 0.34   # past this share of invalid citations the model's answer is not used
MAX_UNSUPPORTED_SHARE = 0.5


@dataclass
class Claim:
    text: str
    cited: list = field(default_factory=list)
    invalid: list = field(default_factory=list)
    factual: bool = False
    support: float | None = None     # best overlap among the cited records; None when nothing valid is cited
    supported: bool | None = None


def _words(text: str) -> set[str]:
    return {w.lower() for w in _WORD.findall(_CITATION.sub(" ", text)) if w.lower() not in _FILLER}


def split_claims(answer: str) -> list[str]:
    parts = []
    for chunk in _SENTENCE.split(answer or ""):
        chunk = chunk.strip(" -*\u2022\t")
        if len(chunk) >= 12:
            parts.append(chunk)
    return parts


def check(answer: str, log_records: dict[str, str], runbook_records: dict[str, str]) -> dict:
    """
    `log_records` maps "L1" to the recorded message sent to the model (plus any facts sent with it);
    `runbook_records` maps "1" to the excerpt sent. Returns a report; nothing here changes the answer.
    """
    known = {**log_records, **runbook_records}
    claims: list[Claim] = []
    for sentence in split_claims(answer):
        refs = _CITATION.findall(sentence)
        claim = Claim(sentence, cited=[r for r in refs if r in known], invalid=[r for r in refs if r not in known])
        claim.factual = bool(_FACTUAL.search(sentence)) and not _HEDGE.search(sentence)
        content = _words(sentence)
        if claim.cited and content:
            best = max(len(content & _words(known[r])) / len(content) for r in claim.cited)
            claim.support = round(best, 2)
            claim.supported = best >= SUPPORT_MIN
        claims.append(claim)

    with_refs = [c for c in claims if c.cited or c.invalid]
    invalid = sorted({r for c in claims for r in c.invalid})
    all_refs = sum(len(c.cited) + len(c.invalid) for c in claims)
    uncited_factual = [c.text for c in claims if c.factual and not c.cited and not c.invalid]
    unsupported = [c.text for c in with_refs if c.cited and c.supported is False]
    judged = [c for c in with_refs if c.cited]
    return {
        "claims": len(claims),
        "cited_claims": len(with_refs),
        "citations": all_refs,
        "invalid_citations": invalid,
        "invalid_share": round(sum(len(c.invalid) for c in claims) / all_refs, 2) if all_refs else 0.0,
        "uncited_factual_claims": uncited_factual[:5],
        "uncited_factual_count": len(uncited_factual),
        "weakly_supported_claims": unsupported[:5],
        "weakly_supported_count": len(unsupported),
        "supported_share": round(sum(1 for c in judged if c.supported) / len(judged), 2) if judged else None,
        "support_method": "word and number overlap between a sentence and the records it cites; a rough test, not proof",
    }


def acceptable(report: dict, needs_citations: bool) -> tuple[bool, str]:
    """Whether the model's answer can be shown as written, and why not."""
    if report["claims"] == 0:
        return False, "the model returned no usable answer"
    if report["invalid_share"] > MAX_INVALID_SHARE and report["citations"]:
        return False, "the answer cites records that were not in the evidence"
    if needs_citations and report["citations"] == 0:
        return False, "the answer cites none of the evidence it was given"
    if report["cited_claims"] and report["weakly_supported_count"] / max(report["cited_claims"], 1) > MAX_UNSUPPORTED_SHARE:
        return False, "most cited sentences do not match the records they cite"
    return True, ""


def strip_invalid(answer: str, invalid: list[str]) -> str:
    """Remove references to records that were not provided, so a made-up source cannot look real."""
    for ref in invalid:
        answer = answer.replace(f"[{ref}]", "[unverified reference removed]")
    return answer


def fallback_text(assessment: dict, items: list[dict]) -> str:
    """The deterministic account of the evidence, in the same shape the model is asked for."""
    lines = []
    observations = assessment.get("observations") or []
    if observations:
        lines.append("What the logs show:")
        # The findings panel numbers records [1], [2]; the answer refers to them as [L1], [L2].
        lines += ["- " + re.sub(r"^\[(\d+)\]", r"[L\1]", o) for o in observations]
    explanations = assessment.get("explanations") or []
    if explanations:
        lines.append("")
        lines.append("Possible explanations (hypotheses, not confirmed):")
        for e in explanations:
            refs = ", ".join(f"[L{n}]" for n in e.get("supported_by", []))
            lines.append(f"- {e['explanation']} {refs}".rstrip())
    for text in assessment.get("conflicts") or []:
        lines.append(f"- Conflict: {text}")
    steps = assessment.get("next_steps") or []
    if steps:
        lines.append("")
        lines.append("What to check next:")
        lines += [f"- {s}" for s in steps]
    if not lines:
        lines.append("The logs do not contain evidence that clearly matches this report.")
    return "\n".join(lines)
