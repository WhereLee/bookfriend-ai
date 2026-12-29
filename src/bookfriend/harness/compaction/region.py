
from __future__ import annotations

import logging
import threading
import uuid
import weakref
from dataclasses import dataclass
from typing import Any, Callable

from ..meter.estimate import estimate_message
from ..session.events import is_internal_user_message
from ..session.payloads import (
    compaction_checkpoint_data,
    compaction_end_data,
    compaction_start_data,
    compaction_summary_data,
)
from ..session.session import Session
from ..session.types import SurfaceOp
from .evidence import (
    EVIDENCE_BUDGETS,
    collect_tool_evidence,
    evidence_budgets,
    missing_tool_anchors,
    render_tool_evidence,
)
from .pairing import (
    SurfaceEntry,
    assert_balanced_region,
    balanced_cut_before,
    balance_profile,
    is_balanced_cut,
    surface_entries,
)
from .types import (
    CompactionError,
    CompactionResult,
    ManualCompactionError,
    SummaryInput,
    SummaryOutput,
)

PREAMBLE = (
    "The following is a summary checkpoint of the earlier conversation. "
    "Use it for continuity; the raw log remains available for audits."
)

log = logging.getLogger(__name__)

_ACTIVE_COMPACTIONS: "weakref.WeakKeyDictionary[Session, str]" = (
    weakref.WeakKeyDictionary()
)
_ACTIVE_LOCK = threading.Lock()


def _mark_active_compaction(session: Session, compaction_id: str) -> None:
    with _ACTIVE_LOCK:
        _ACTIVE_COMPACTIONS[session] = compaction_id


def _clear_active_compaction(session: Session, compaction_id: str) -> None:
    with _ACTIVE_LOCK:
        if _ACTIVE_COMPACTIONS.get(session) == compaction_id:
            del _ACTIVE_COMPACTIONS[session]


def _is_active_compaction(session: Session, compaction_id: str) -> bool:
    with _ACTIVE_LOCK:
        return _ACTIVE_COMPACTIONS.get(session) == compaction_id


@dataclass(frozen=True)
class SelectedRange:
    start_seq: int
    end_seq: int
    entries: tuple[SurfaceEntry, ...]
    shadowed_seqs: tuple[int, ...]
    shadowed_token_count: int


class RangeChangedError(CompactionError):
    pass


def inspect_open_turn(session: Session) -> int | None:
    open_turn: int | None = None
    for event in session.events:
        if event.type == "turn/start":
            open_turn = int(event.data.get("turn", 0))
        elif event.type == "turn/end":
            open_turn = None
    return open_turn


def unmatched_compaction_start(session: Session) -> str | None:
    waiting: dict[str, int] = {}
    for event in session.events:
        if event.type == "session/end-seed":
            waiting = {
                key: seq for key, seq in waiting.items() if seq > event.seq
            }
        elif event.type == "compaction/start":
            waiting[str(event.data.get("compactionId"))] = event.seq
        elif event.type == "compaction/end":
            waiting.pop(str(event.data.get("compactionId")), None)
    if not waiting:
        return None
    return min(waiting, key=lambda key: waiting[key])


def select_range(
    session: Session,
    nodes: tuple[Any, ...],
    *,
    retain_tokens: int | None = None,
    pinned_seqs: frozenset[int] = frozenset(),
) -> SelectedRange | None:

    entries = surface_entries(session)
    surface_seqs = tuple(entry.seq for entry in entries)
    node_seqs = tuple(getattr(node, "seq") for node in nodes)
    if surface_seqs != node_seqs:
        raise RangeChangedError("surface changed since measurement", code="changed")
    if len(entries) < 2:
        return None
    first_index = 1 if entries[0].is_system else 0
    system_index = next(
        (index for index, entry in enumerate(entries) if entry.is_system), None
    )
    if system_index not in (None, 0):
        raise RangeChangedError(
            "system message is not the surface head; reorder before compacting",
            code="changed",
        )
    profile = balance_profile(entries)
    prices = {node.seq: node.heuristic for node in nodes}
    retain = 0 if retain_tokens is None else retain_tokens
    keep_index = len(entries)
    total = 0
    while keep_index > first_index and total < retain:
        keep_index -= 1
        total += prices.get(entries[keep_index].seq, 0)
    end_index = keep_index - 1
    if (
        system_index is not None
        and system_index >= first_index
        and end_index >= system_index
    ):
        end_index = system_index - 1
    while end_index >= first_index and profile[end_index] != 0:
        end_index -= 1
    if end_index < first_index:
        return None
    start_index = balanced_cut_before(profile, first_index)
    if pinned_seqs:
        pinned_indices = [
            index
            for index, entry in enumerate(entries)
            if entry.seq in pinned_seqs and first_index <= index <= end_index
        ]
        if pinned_indices:
            candidate = max(pinned_indices) + 1
            if candidate > end_index:
                return None
            if is_balanced_cut(profile, candidate):
                start_index = max(start_index, candidate)
            else:
                start_index = max(start_index, balanced_cut_before(profile, candidate))
    if start_index < 0 or start_index > end_index:
        return None
    if system_index is not None and start_index <= system_index <= end_index:
        return None
    assert_balanced_region(entries, start_index, end_index)
    selected = entries[start_index : end_index + 1]
    if not selected:
        return None
    shadowed_seqs = tuple(entry.seq for entry in selected)
    return SelectedRange(
        start_seq=selected[0].seq,
        end_seq=selected[-1].seq,
        entries=selected,
        shadowed_seqs=shadowed_seqs,
        shadowed_token_count=sum(
            prices.get(entry.seq, 0) for entry in selected
        ),
    )


def first_user_brief_seqs(
    session: Session,
    *,
    max_tokens: int,
) -> frozenset[int]:
    if max_tokens <= 0:
        return frozenset()
    for entry in surface_entries(session):
        if entry.is_system or entry.event.type != "user/message":
            continue
        message = entry.message
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        if is_internal_user_message(message):
            continue
        if estimate_message(message) <= max_tokens:
            return frozenset({entry.seq})
        return frozenset()
    return frozenset()


def validate_region(session: Session, start_seq: int, end_seq: int) -> SelectedRange:
    entries = surface_entries(session)
    positions = {entry.seq: index for index, entry in enumerate(entries)}
    if start_seq not in positions or end_seq not in positions:
        raise RangeChangedError(
            "compaction range endpoints are not on the surface", code="changed"
        )
    start_index = positions[start_seq]
    end_index = positions[end_seq]
    if start_index > end_index:
        raise RangeChangedError("range start must precede end", code="changed")
    system_positions = [
        index for index, entry in enumerate(entries) if entry.is_system
    ]
    if system_positions and system_positions[0] != 0:
        raise RangeChangedError(
            "system message is not the surface head; reorder before compacting",
            code="changed",
        )
    if entries[start_index].is_system or entries[end_index].is_system:
        raise RangeChangedError("compaction must not include the system head")
    assert_balanced_region(entries, start_index, end_index)
    selected = entries[start_index : end_index + 1]
    return SelectedRange(
        start_seq=start_seq,
        end_seq=end_seq,
        entries=selected,
        shadowed_seqs=tuple(entry.seq for entry in selected),
        shadowed_token_count=sum(
            estimate_message(entry.message) if entry.message else 0
            for entry in selected
        ),
    )


def frame_summary(blocks: tuple[dict[str, Any], ...]) -> tuple[dict[str, Any], ...]:
    text_parts: list[str] = []
    for block in blocks:
        kind = block.get("type")
        if kind == "text":
            text_parts.append(str(block.get("text") or ""))
        elif kind == "reasoning":
            continue
        else:
            raise CompactionError(
                f"unsupported summary block type: {kind!r}", code="summary"
            )
    body = "\n".join(part for part in text_parts if part)
    framed = (
        f"{PREAMBLE}\n\n<compacted-summary>\n{body}\n</compacted-summary>"
    )
    return ({"type": "text", "text": framed},)


def _summary_text(blocks: tuple[dict[str, Any], ...]) -> str:
    return "\n".join(
        str(block.get("text") or "")
        for block in blocks
        if isinstance(block, dict) and block.get("type") == "text"
    )


def _with_tool_evidence(
    blocks: tuple[dict[str, Any], ...],
    entries: tuple[SurfaceEntry, ...],
    shadowed_token_count: int,
    budgets: tuple[int, ...] = (),
) -> tuple[tuple[dict[str, Any], ...], tuple[dict[str, Any], ...]] | None:
    evidence = collect_tool_evidence(entries)
    if not evidence:
        return None
    missing = missing_tool_anchors(_summary_text(blocks), evidence)
    if not missing:
        return None
    active = budgets or EVIDENCE_BUDGETS
    candidates = [
        render_tool_evidence(missing, budget) for budget in active
    ]
    candidates.append(
        render_tool_evidence(missing, max(active), compact=True)
    )
    for ledger in candidates:
        if not ledger:
            continue
        candidate = (*blocks, {"type": "text", "text": ledger})
        framed = frame_summary(candidate)
        tokens = estimate_message({"role": "user", "content": list(framed)})
        if tokens < shadowed_token_count:
            return candidate, framed
    return None


def _close_once(
    session: Session,
    compaction_id: str,
    *,
    owner: int | None,
    error: str,
) -> bool:
    try:
        session.append(
            "compaction/end",
            compaction_end_data(compaction_id, owner, error=error),
        )
        return True
    except Exception:
        log.warning(
            "compaction: failed to append compaction/end for %r; the span "
            "stays open until recovery",
            compaction_id,
            exc_info=True,
        )
        return False


def recover_stale_compaction(
    session: Session,
    *,
    owner: int | None = None,
    error: str = "recovered: compaction did not close",
) -> str | None:

    with session.lock:
        busy = unmatched_compaction_start(session)
        if busy is None:
            return None
        if _is_active_compaction(session, busy):
            return None
        if not _close_once(
            session,
            busy,
            owner=owner,
            error=error,
        ):
            return None
    log.warning(
        "compaction: closed stale compaction %r left open by an earlier "
        "failure",
        busy,
    )
    return busy


def _stability_check(
    session: Session,
    range_: SelectedRange,
    *,
    stability: str,
    prepared_surface: tuple[int, ...],
) -> None:
    entries = surface_entries(session)
    if stability == "selected-span":
        positions = {entry.seq: index for index, entry in enumerate(entries)}
        if range_.start_seq not in positions or range_.end_seq not in positions:
            raise RangeChangedError(
                "selected span disappeared during compaction", code="changed"
            )
        probe = validate_region(session, range_.start_seq, range_.end_seq)
        if probe.shadowed_seqs != range_.shadowed_seqs:
            raise RangeChangedError(
                "selected span contents changed during compaction", code="changed"
            )
        return
    current = tuple(entry.seq for entry in entries)
    if current != prepared_surface:
        raise RangeChangedError(
            "surface changed during compaction", code="changed"
        )


def compact_region(
    session: Session,
    range_: SelectedRange,
    summarize: Callable[[SummaryInput], SummaryOutput],
    *,
    owner: int | None,
    stability: str = "whole-surface",
    flush: Callable[[], None] | None = None,
    evidence_budget_chars: int | None = None,
) -> CompactionResult:

    if stability not in {"whole-surface", "selected-span"}:
        raise ValueError("stability must be whole-surface or selected-span")
    open_turn = inspect_open_turn(session)
    if owner is None and open_turn is not None:
        raise ManualCompactionError(
            "manual compaction requires no open turn", code="busy"
        )
    if owner is not None and open_turn != owner:
        raise ManualCompactionError(
            "automatic compaction owner does not match the open turn",
            code="busy",
        )
    entries = surface_entries(session)
    positions = {entry.seq: index for index, entry in enumerate(entries)}
    if range_.start_seq not in positions or range_.end_seq not in positions:
        raise ManualCompactionError("range changed", code="changed")
    validate_region(session, range_.start_seq, range_.end_seq)
    prepared_surface = tuple(entry.seq for entry in entries)

    compaction_id = f"cmp_{uuid.uuid4().hex}"
    with session.lock:
        busy = unmatched_compaction_start(session)
        if busy is not None:
            if recover_stale_compaction(session, owner=owner) is None:
                raise ManualCompactionError(
                    f"compaction {busy!r} is still running", code="busy"
                )
        session.append(
            "compaction/start",
            compaction_start_data(compaction_id, owner),
        )
        _mark_active_compaction(session, compaction_id)

    closed = False
    try:
        output, blocks, framed = _summarize_region(
            session, range_, summarize, evidence_budget_chars
        )
        _stability_check(
            session,
            range_,
            stability=stability,
            prepared_surface=prepared_surface,
        )
        summary_seq, message_seq, end_seq = _commit_compaction_events(
            session,
            compaction_id=compaction_id,
            owner=owner,
            range_=range_,
            blocks=blocks,
            framed=framed,
            output=output,
        )
        closed = True
        if flush is not None:
            try:
                flush()
            except Exception as error:
                raise ManualCompactionError(
                    f"compaction persisted but flush failed: {error}",
                    code="persistence",
                ) from error
        return CompactionResult(
            compaction_id=compaction_id,
            start_seq=message_seq,
            summary_seq=summary_seq,
            end_seq=end_seq,
            summary=framed,
            shadowed_range=(range_.start_seq, range_.end_seq),
            shadowed_seqs=range_.shadowed_seqs,
            shadowed_token_count=range_.shadowed_token_count,
        )
    except ManualCompactionError:
        raise
    except Exception as error:
        if not closed:
            _close_once(
                session,
                compaction_id,
                owner=owner,
                error=str(error) or type(error).__name__,
            )
        code = getattr(error, "code", "commit")
        if code not in ManualCompactionError.CODES:
            code = "commit"
        raise ManualCompactionError(str(error), code=code) from error
    finally:
        _clear_active_compaction(session, compaction_id)


def _summarize_region(
    session: Session,
    range_: SelectedRange,
    summarize: Callable[[SummaryInput], SummaryOutput],
    evidence_budget_chars: int | None,
) -> tuple[SummaryOutput, tuple[Any, ...], tuple[Any, ...]]:
    input_messages = tuple(
        entry.message
        for entry in range_.entries
        if isinstance(entry.message, dict)
    )
    header = _latest_header(session)
    input_ = SummaryInput(
        messages=input_messages,
        tools=tuple(header.get("tools") or ()) if header else (),
    )
    output = summarize(input_)
    blocks = tuple(output.blocks)
    framed = frame_summary(blocks)
    framed_tokens = estimate_message(
        {"role": "user", "content": list(framed)}
    )
    fitted = _with_tool_evidence(
        blocks,
        range_.entries,
        range_.shadowed_token_count,
        evidence_budgets(evidence_budget_chars)
        if evidence_budget_chars is not None
        else (),
    )
    if fitted is not None:
        blocks, framed = fitted
        framed_tokens = estimate_message(
            {"role": "user", "content": list(framed)}
        )
    if framed_tokens >= range_.shadowed_token_count:
        raise CompactionError(
            "summary is not smaller than the shadowed span", code="summary"
        )
    return output, blocks, framed


def _commit_compaction_events(
    session: Session,
    *,
    compaction_id: str,
    owner: int | None,
    range_: SelectedRange,
    blocks: tuple[Any, ...],
    framed: tuple[Any, ...],
    output: SummaryOutput,
) -> tuple[int, int, int]:
    summary_event = session.append(
        "compaction/summary",
        compaction_summary_data(
            compaction_id,
            summary=list(blocks),
            shadowed_range=(range_.start_seq, range_.end_seq),
            shadowed_seqs=list(range_.shadowed_seqs),
            shadowed_token_count=range_.shadowed_token_count,
            provider=output.provider,
            model=output.model,
            max_tokens=output.max_tokens,
            usage=output.usage,
            usage_estimated=output.usage_estimated,
            raw_output=(
                list(output.raw_output)
                if output.raw_output is not None
                else None
            ),
            llm_stream_call=output.llm_stream_call,
        ),
    )
    sources = tuple(
        dict.fromkeys(
            (range_.start_seq, summary_event.seq, *range_.shadowed_seqs)
        )
    )
    message_event = session.append(
        "user/message",
        compaction_checkpoint_data(framed, compaction_id),
        surface_op=SurfaceOp(
            "replace", range_.start_seq, range_.end_seq
        ),
        source_event_seqs=sources,
    )
    end_event = session.append(
        "compaction/end",
        compaction_end_data(compaction_id, owner),
    )
    return summary_event.seq, message_event.seq, end_event.seq


def _latest_header(session: Session) -> dict | None:
    for event in reversed(session.events):
        if event.type == "request/header":
            value = event.data.get("header")
            if isinstance(value, dict):
                return value
    return None


__all__ = [
    "PREAMBLE",
    "RangeChangedError",
    "SelectedRange",
    "compact_region",
    "frame_summary",
    "inspect_open_turn",
    "recover_stale_compaction",
    "select_range",
    "unmatched_compaction_start",
    "validate_region",
]
