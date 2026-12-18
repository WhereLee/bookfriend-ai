
from __future__ import annotations

import inspect
from typing import Any, Callable

from ..llm.cancel import CancelToken
from ..meter.meter import TokenMeter
from ..session.session import Session
from ..standards import DEFAULT_TOKEN_POLICY
from .pruner import PruneConfig, prune_session
from .pairing import surface_entries
from .region import (
    RangeChangedError,
    SelectedRange,
    compact_region,
    first_user_brief_seqs,
    inspect_open_turn,
    recover_stale_compaction,
    select_range,
    unmatched_compaction_start,
    validate_region,
)
from .types import (
    CompactSpec,
    CompactionError,
    CompactionResult,
    ManualCompactionError,
    SummaryInput,
    SummaryOutput,
)

MODEL_SWITCH_COMPACTION_FAILED = "MODEL_SWITCH_COMPACTION_FAILED"


class BasicCompactionEngine:
    def __init__(
        self,
        *,
        ask_model: Callable[[SummaryInput], SummaryOutput],
        meter: TokenMeter,
        spec: CompactSpec,
        prune_config: PruneConfig | None = None,
        provider: str | None = None,
        model: str | None = None,
        summary_error_recover: Callable[[BaseException], bool] | None = None,
    ) -> None:
        self.ask_model = ask_model
        self.summary_error_recover = summary_error_recover
        parameters = inspect.signature(ask_model).parameters
        self._ask_supports_signal = "signal" in parameters
        self.meter = meter
        self.spec = spec
        self.prune_config = prune_config or PruneConfig.from_tokens(
            spec.prune_tokens
        )
        self.provider = provider
        self.model = model

    def _summarize(
        self,
        range_: SelectedRange,
        session: Session,
        tools: tuple[Any, ...] = (),
        signal: CancelToken | None = None,
        deadline: float | None = None,
    ) -> SummaryOutput:
        provider, model = self._route(session)
        system_message: dict[str, Any] | None = None
        probes = surface_entries(session)
        if probes and probes[0].is_system and isinstance(probes[0].message, dict):
            system_message = probes[0].message
        messages: list[dict[str, Any]] = []
        if system_message is not None:
            messages.append(system_message)
        messages.extend(
            entry.message
            for entry in range_.entries
            if isinstance(entry.message, dict) and not entry.is_system
        )
        input_ = SummaryInput(
            messages=tuple(messages),
            tools=tuple(tools),
            provider=provider,
            model=model,
            max_tokens=self.spec.summary_max_tokens,
            deadline=deadline,
        )
        if self._ask_supports_signal:
            return self.ask_model(input_, signal=signal)
        return self.ask_model(input_)

    def _route(self, session: Session) -> tuple[str | None, str | None]:
        if self.provider and self.model:
            return self.provider, self.model
        for event in reversed(session.events):
            if event.type == "request/header":
                header = event.data.get("header")
                if isinstance(header, dict):
                    return (
                        header.get("provider") or self.provider,
                        header.get("model") or self.model,
                    )
            if event.type == "assistant/message":
                source = event.data.get("message", {}).get("source")
                if isinstance(source, dict):
                    return (
                        source.get("provider") or self.provider,
                        source.get("model") or self.model,
                    )
        return self.provider, self.model

    def _compact(
        self,
        session: Session,
        *,
        owner: int | None,
        retain_tokens: int,
        require_below_threshold: bool,
        trigger: str,
        header: dict | None = None,
        tools: tuple[Any, ...] | None = None,
        extra_tokens: int = 0,
        signal: CancelToken | None = None,
        deadline: float | None = None,
    ) -> CompactionResult | None:
        measurement = self.meter.measure(session, header=header, tools=tools)
        if (
            measurement.total + extra_tokens < self.spec.threshold
            and trigger == "pre-step"
        ):
            return None
        pinned = (
            first_user_brief_seqs(session, max_tokens=self.spec.retain)
            if self.spec.pin_first_user_brief
            else frozenset()
        )
        range_ = select_range(
            session,
            measurement.nodes,
            retain_tokens=retain_tokens,
            pinned_seqs=pinned,
        )
        if range_ is None and pinned:
            range_ = select_range(
                session,
                measurement.nodes,
                retain_tokens=retain_tokens,
            )
        if range_ is None:
            if require_below_threshold:
                raise CompactionError(
                    "context pressure exceeds the threshold but no compactable "
                    "range is available",
                    code=MODEL_SWITCH_COMPACTION_FAILED,
                )
            return None
        def summarize(_input) -> SummaryOutput:
            try:
                return self._summarize(
                    range_,
                    session,
                    tuple(tools or ()),
                    signal,
                    deadline=deadline,
                )
            except BaseException as error:
                if (
                    self.summary_error_recover is not None
                    and (signal is None or not signal.cancelled)
                    and self.summary_error_recover(error)
                ):
                    return self._summarize(
                        range_,
                        session,
                        tuple(tools or ()),
                        signal,
                        deadline=deadline,
                    )
                raise

        return compact_region(
            session,
            range_,
            summarize,
            owner=owner,
            stability="whole-surface",
            evidence_budget_chars=DEFAULT_TOKEN_POLICY.chars_budget(
                self.spec.evidence_tokens
            ),
        )

    def compact_if_needed(
        self,
        session: Session,
        *,
        trigger: str = "pre-step",
        owner: int | None = None,
        header: dict | None = None,
        require_below_threshold: bool = False,
        tools: tuple[Any, ...] | None = None,
        extra_tokens: int = 0,
        signal: CancelToken | None = None,
        deadline: float | None = None,
    ) -> CompactionResult | None:
        if signal is not None:
            signal.raise_if_cancelled()
        if trigger not in {"pre-step", "context-overflow"}:
            raise ValueError(f"unsupported compaction trigger: {trigger!r}")
        if (
            isinstance(extra_tokens, bool)
            or not isinstance(extra_tokens, int)
            or extra_tokens < 0
        ):
            raise ValueError("extra_tokens must be a non-negative integer")
        recover_stale_compaction(session, owner=owner)
        prune_session(session, self.prune_config)
        if trigger == "pre-step":
            measurement = self.meter.measure(
                session, header=header, tools=tools
            )
            if measurement.total + extra_tokens < self.spec.threshold:
                return None
        result: CompactionResult | None = None
        for _attempt in range(1 + self.spec.compaction_retries):
            try:
                result = self._compact(
                    session,
                    owner=owner,
                    retain_tokens=(
                        0 if trigger == "context-overflow" else self.spec.retain
                    ),
                    require_below_threshold=require_below_threshold,
                    trigger=trigger,
                    header=header,
                    tools=tools,
                    extra_tokens=extra_tokens,
                    signal=signal,
                    deadline=deadline,
                )
            except ManualCompactionError as error:
                if error.code == "busy":
                    return None
                raise
            if result is None:
                return None
            after = self.meter.measure(
                session, header=header, tools=tools
            )
            if after.total + extra_tokens < self.spec.threshold:
                return result
            if trigger == "context-overflow":
                return result
        if require_below_threshold:
            raise CompactionError(
                "context pressure remains above threshold after compaction",
                code=MODEL_SWITCH_COMPACTION_FAILED,
            )
        return result

    def compact_now(
        self,
        session: Session,
        *,
        tools: tuple[Any, ...] = (),
        signal: CancelToken | None = None,
        deadline: float | None = None,
    ) -> CompactionResult | None:
        if signal is not None:
            signal.raise_if_cancelled()
        if inspect_open_turn(session) is not None:
            raise ManualCompactionError(
                "manual compaction requires an idle agent", code="busy"
            )
        recover_stale_compaction(session)
        if unmatched_compaction_start(session) is not None:
            raise ManualCompactionError("another compaction is running", code="busy")
        try:
            measurement = self.meter.measure(session)
            pinned = (
                first_user_brief_seqs(session, max_tokens=self.spec.retain)
                if self.spec.pin_first_user_brief
                else frozenset()
            )
            range_ = select_range(
                session,
                measurement.nodes,
                retain_tokens=self.spec.retain,
                pinned_seqs=pinned,
            )
            if range_ is None and pinned:
                range_ = select_range(
                    session,
                    measurement.nodes,
                    retain_tokens=self.spec.retain,
                )
        except RangeChangedError as error:
            raise ManualCompactionError(str(error), code="changed") from error
        except ValueError as error:
            raise ManualCompactionError(str(error), code="changed") from error
        if range_ is None:
            return None
        try:
            try:
                validate_region(session, range_.start_seq, range_.end_seq)
            except ValueError as error:
                raise ManualCompactionError(str(error), code="changed") from error
            def summarize(_input) -> SummaryOutput:
                try:
                    return self._summarize(
                        range_,
                        session,
                        tuple(tools),
                        signal=signal,
                        deadline=deadline,
                    )
                except BaseException as error:
                    if (
                        self.summary_error_recover is not None
                        and (signal is None or not signal.cancelled)
                        and self.summary_error_recover(error)
                    ):
                        return self._summarize(
                            range_,
                            session,
                            tuple(tools),
                            signal=signal,
                            deadline=deadline,
                        )
                    raise

            return compact_region(
                session,
                range_,
                summarize,
                owner=None,
                stability="selected-span",
                flush=session.flush,
                evidence_budget_chars=DEFAULT_TOKEN_POLICY.chars_budget(
                    self.spec.evidence_tokens
                ),
            )
        except ManualCompactionError:
            raise
        except RangeChangedError as error:
            raise ManualCompactionError(str(error), code="changed") from error
        except CompactionError as error:
            code = error.code if error.code in ManualCompactionError.CODES else "summary"
            raise ManualCompactionError(str(error), code=code) from error


__all__ = ["BasicCompactionEngine", "MODEL_SWITCH_COMPACTION_FAILED"]
