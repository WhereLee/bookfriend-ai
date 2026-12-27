"""Deterministic lexical tokenisation and scoring helpers.

Only lexical signals are used: ASCII identifiers/words plus Chinese character
bigrams. No stemming, synonyms, embeddings or external NLP.
"""

from __future__ import annotations

import math
import re

_ASCII_RE = re.compile(r"[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_PART_RE = re.compile(r"[-_]+")

# Path segments that carry no topical signal.
GENERIC_SEGMENTS = frozenset(
    {
        "src",
        "bookfriend",
        "frontend",
        "tests",
        "test",
        "py",
        "ts",
        "tsx",
        "js",
        "jsx",
        "mjs",
        "json",
        "md",
        "index",
        "__init__",
        "web",
    }
)

# Very common English function words that should not drive symbol/module hits.
STOP_ASCII = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "this",
        "that",
        "these",
        "those",
        "there",
        "their",
        "them",
        "they",
        "are",
        "was",
        "were",
        "will",
        "would",
        "could",
        "should",
        "have",
        "has",
        "had",
        "not",
        "but",
        "into",
        "onto",
        "over",
        "under",
        "then",
        "than",
        "when",
        "where",
        "which",
        "what",
        "who",
        "why",
        "how",
        "can",
        "may",
        "might",
        "must",
        "need",
        "needs",
        "use",
        "used",
        "using",
        "make",
        "makes",
        "made",
        "get",
        "gets",
        "set",
        "sets",
        "add",
        "adds",
        "fix",
        "fixes",
        "bug",
        "bugs",
        "issue",
        "issues",
        "change",
        "changes",
        "update",
        "updates",
        "task",
        "tasks",
        "code",
        "file",
        "files",
        "line",
        "lines",
        "new",
        "old",
        "all",
        "any",
        "each",
        "more",
        "less",
        "only",
        "also",
        "just",
        "like",
        "via",
        "per",
        "yes",
        "its",
        "your",
        "our",
        "run",
        "runs",
        "running",
        "test",
        "tests",
        "true",
        "false",
        "null",
        "none",
        "error",
        "errors",
    }
)


def _camel_parts(raw: str) -> list[str]:
    spaced = _CAMEL_BOUNDARY.sub("_", raw)
    return [part for part in spaced.split("_") if part]


def ascii_tokens(text: str) -> list[str]:
    """Return ordered, unique ASCII tokens (raw, snake/kebab and camel parts)."""
    seen: set[str] = set()
    ordered: list[str] = []

    def add(token: str) -> None:
        token = token.lower()
        if token and token not in seen:
            seen.add(token)
            ordered.append(token)

    for match in _ASCII_RE.finditer(text):
        raw = match.group(0)
        add(raw)
        for part in _PART_RE.split(raw):
            add(part)
            for camel in _camel_parts(part):
                add(camel)
    return ordered


def cjk_tokens(text: str) -> list[str]:
    """Return ordered, unique Chinese bigrams (single chars for 1-char runs)."""
    seen: set[str] = set()
    ordered: list[str] = []

    def add(token: str) -> None:
        if token not in seen:
            seen.add(token)
            ordered.append(token)

    for match in _CJK_RE.finditer(text):
        run = match.group(0)
        if len(run) == 1:
            add(run)
            continue
        for index in range(len(run) - 1):
            add(run[index : index + 2])
    return ordered


def tokenize(text: str) -> list[str]:
    """Ordered unique lexical tokens for task/field text."""
    return ascii_tokens(text) + cjk_tokens(text)


def merge_token_weights(fields: list[tuple[str, float]]) -> dict[str, float]:
    """Collapse weighted text fields into ``token -> max weight``."""
    weights: dict[str, float] = {}
    for text, weight in fields:
        if not text or weight <= 0:
            continue
        for token in tokenize(text):
            if weight > weights.get(token, 0.0):
                weights[token] = weight
    return weights


def path_tokens(path: str, extra_generic: set[str] | None = None) -> list[str]:
    """Topical tokens from a repo-relative path/glob."""
    generic = GENERIC_SEGMENTS if extra_generic is None else GENERIC_SEGMENTS | extra_generic
    seen: set[str] = set()
    ordered: list[str] = []

    def add(token: str) -> None:
        token = token.lower()
        if not token or token in generic or token in seen:
            return
        seen.add(token)
        ordered.append(token)

    for segment in re.split(r"[/.]+", path):
        for piece in _PART_RE.split(segment):
            for camel in _camel_parts(piece):
                add(camel)
            add(piece)
    return ordered


def pattern_weights(pattern: str) -> dict[str, float]:
    """Weights for a code/tests glob: basename tokens matter most."""
    cleaned = re.sub(r"[*?]", "", pattern)
    directory, _, basename = cleaned.rpartition("/")
    weights: dict[str, float] = {}
    for token in path_tokens(basename):
        weights[token] = max(weights.get(token, 0.0), 3.0)
    for token in path_tokens(directory):
        weights[token] = max(weights.get(token, 0.0), 1.2)
    return weights


def token_idf(docs: list[dict[str, float]]) -> dict[str, float]:
    """Smoothed inverse document frequency across a small corpus of docs."""
    total = len(docs)
    frequency: dict[str, int] = {}
    for doc in docs:
        for token in doc:
            frequency[token] = frequency.get(token, 0) + 1
    return {
        token: math.log((total + 1) / (count + 1)) + 1.0
        for token, count in frequency.items()
    }


def score_token_docs(
    task_tokens: list[str],
    docs: list[dict[str, float]],
    idf: dict[str, float],
) -> list[tuple[float, list[str]]]:
    """Score each doc; return ``(score, matched tokens by contribution)``."""
    results: list[tuple[float, list[str]]] = []
    for doc in docs:
        contributions: list[tuple[str, float]] = []
        for token in task_tokens:
            weight = doc.get(token)
            if not weight:
                continue
            contribution = weight * idf.get(token, 1.0)
            contributions.append((token, contribution))
        contributions.sort(key=lambda item: (-item[1], item[0]))
        score = sum(item[1] for item in contributions)
        results.append((score, [item[0] for item in contributions]))
    return results
