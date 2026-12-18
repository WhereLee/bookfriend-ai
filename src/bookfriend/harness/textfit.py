from __future__ import annotations

from typing import Callable

from .meter.estimate import estimate_text


def fit_prefix(text: str, budget: int) -> str:
    if budget <= 0 or not text:
        return ""
    low = 0
    high = len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if estimate_text(text[:middle]) <= budget:
            low = middle
        else:
            high = middle - 1
    return text[:low]


def fit_suffix(text: str, budget: int) -> str:
    if budget <= 0 or not text:
        return ""
    low = 0
    high = len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if estimate_text(text[-middle:]) <= budget:
            low = middle
        else:
            high = middle - 1
    return text[-low:] if low else ""


def fit_head_tail(
    text: str,
    *,
    max_tokens: int,
    head_ratio: float,
    tail_ratio: float,
    marker_for_omitted: Callable[[int], str],
) -> tuple[str, int] | None:
    original = estimate_text(text)
    if original <= max_tokens:
        return None
    marker = marker_for_omitted(0)
    head = ""
    tail = ""
    for _attempt in range(4):
        available = max_tokens - estimate_text(marker)
        if available <= 0:
            return None
        head = fit_prefix(text, int(available * head_ratio))
        tail = fit_suffix(text, int(available * tail_ratio))
        omitted = max(0, len(text) - len(head) - len(tail))
        next_marker = marker_for_omitted(omitted)
        if next_marker == marker:
            break
        marker = next_marker
    available = max(0, max_tokens - estimate_text(marker))
    head = fit_prefix(text, int(available * head_ratio))
    tail = fit_suffix(text, int(available * tail_ratio))
    while head or tail:
        omitted = max(0, len(text) - len(head) - len(tail))
        marker = marker_for_omitted(omitted)
        pruned = head + marker + tail
        if estimate_text(pruned) <= max_tokens:
            if estimate_text(pruned) >= original:
                return None
            return pruned, omitted
        if len(head) >= len(tail):
            head = head[:-1]
        else:
            tail = tail[1:]
    return None


__all__ = ["fit_head_tail", "fit_prefix", "fit_suffix"]
