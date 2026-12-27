"""
A compact Drain-style template miner, kept here only to be compared with the
regex normaliser in clustering.py. It is not used by the application.

Drain (He et al., ICWS 2017) routes each message down a fixed-depth tree by its
token count and first tokens, then joins the most similar template in the leaf if
it is similar enough, turning differing tokens into wildcards. It needs no
variable patterns, but it is stateful (the result depends on the order messages
arrive) and it learns wildcards, so it can merge messages that differ in a word
that matters.
"""
import re

WILDCARD = "<*>"
_DIGIT = re.compile(r"\d")


class DrainLite:
    def __init__(self, depth: int = 3, similarity: float = 0.5, max_children: int = 100):
        self.depth, self.similarity, self.max_children = depth, similarity, max_children
        self.root: dict = {}
        self.templates: list[list[str]] = []

    def _route_token(self, token: str) -> str:
        return WILDCARD if _DIGIT.search(token) else token

    def _similarity(self, template: list[str], tokens: list[str]) -> float:
        equal = sum(1 for a, b in zip(template, tokens) if a == b and a != WILDCARD)
        return equal / len(tokens)

    def add(self, message: str) -> int:
        tokens = message.split()
        if not tokens:
            return -1
        node = self.root.setdefault(len(tokens), {})
        for token in tokens[: self.depth]:
            key = self._route_token(token)
            if key not in node:
                key = key if len(node) < self.max_children else WILDCARD
            node = node.setdefault(key, {})
        leaf = node.setdefault("_ids", [])
        best, best_score = None, -1.0
        for template_id in leaf:
            score = self._similarity(self.templates[template_id], tokens)
            if score > best_score:
                best, best_score = template_id, score
        if best is not None and best_score >= self.similarity:
            template = self.templates[best]
            for position, token in enumerate(tokens):
                if template[position] != token:
                    template[position] = WILDCARD
            return best
        self.templates.append(list(self._route_token(t) if _DIGIT.search(t) else t for t in tokens))
        leaf.append(len(self.templates) - 1)
        return len(self.templates) - 1
