"""Deterministic routing based exclusively on public task text."""

import re
import unicodedata

from .models import Selection


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def hits(text, triggers):
    candidates = []
    for word in set(map(normalize, triggers)):
        pattern = re.escape(word)
        if word.isascii():
            pattern = r"(?<![a-z0-9_])" + pattern + r"(?![a-z0-9_])"
        for match in re.finditer(pattern, text):
            candidates.append((-len(word), match.start(), word))
    used = set()
    result = set()
    for _, pos, word in sorted(candidates):
        indexes = range(pos, pos + len(word))
        if word not in result and used.isdisjoint(indexes):
            used.update(indexes)
            result.add(word)
    return result


def select(task, options, catalog):
    if options.mode != "auto":
        return Selection(name=options.name, reason=options.mode)
    title, body = normalize(task.title), normalize(task.description)
    scores = []
    for meta in catalog.entries.values():
        first = hits(title, meta.triggers)
        score = 3 * len(first) + len(hits(body, meta.triggers) - first)
        scores.append((score, meta.name))
    scores.sort(reverse=True)
    score, name = scores[0]
    if score < 3:
        return Selection(reason="low_score", score=score)
    if len(scores) > 1 and score - scores[1][0] < 2:
        return Selection(reason="ambiguous", score=score)
    return Selection(name=name, reason="matched", score=score)
