
from __future__ import annotations

import logging
import uuid
from typing import Any, Protocol

from bookfriend.app.citations import TurnCitationsPolicy
from bookfriend.quota import (
    QuotaConflictError,
    QuotaContextError,
    QuotaError,
    QuotaInsufficientCreditsError,
    QuotaTurn,
    QuotaUnavailableError,
    QuotaValidationError,
)
from bookfriend.usage import snapshot_to_quota_usage

log = logging.getLogger(__name__)


class TurnHooks(Protocol):
    def create_policy(self, session: Any) -> Any: ...

    def reserve(
        self,
        runtime: Any,
        *,
        client_message_id: str | None,
        user_id: int | None,
        context_error: str,
        turn_number: int,
    ) -> Any | None: ...

    def finish(
        self,
        runtime: Any,
        *,
        fallback_outcome: str = "ERROR",
        fallback_reason: str = "turn_not_started",
    ) -> None: ...

    def abort(
        self,
        runtime: Any,
        turn: Any,
        *,
        fallback_outcome: str,
        fallback_reason: str,
    ) -> None: ...


class BookfriendTurnHooks:
    def create_policy(self, session: Any) -> Any:
        return TurnCitationsPolicy(session)

    def reserve(
        self,
        runtime: Any,
        *,
        client_message_id: str | None,
        user_id: int | None,
        context_error: str,
        turn_number: int,
    ) -> QuotaTurn | None:
        quota = runtime.harness.quota
        if quota is None:
            return None
        config = quota.config
        if user_id is None:
            if getattr(config, "require_context", False):
                raise QuotaContextError(context_error or "missing")
            if context_error:
                log.warning(
                    "session %s: gateway context %s; running turn without quota",
                    runtime.session.id,
                    context_error,
                )
            return None
        reserve_key = (
            client_message_id
            if client_message_id and len(client_message_id) <= 128
            else f"srv-{uuid.uuid4().hex}"
        )
        start_seq = runtime.session.snapshot()[0]
        usage_base = runtime.usage.snapshot()
        try:
            reservation = quota.reserve(
                user_id=user_id,
                session_id=runtime.session.id,
                client_message_id=reserve_key,
            )
        except (
            QuotaInsufficientCreditsError,
            QuotaConflictError,
            QuotaValidationError,
            QuotaContextError,
        ):
            raise
        except QuotaError as error:
            if not getattr(config, "fail_open", False):
                log.warning(
                    "session %s: quota reserve unavailable for user %s: %s; "
                    "failing closed",
                    runtime.session.id,
                    user_id,
                    error,
                )
                raise
            log.warning(
                "session %s: quota reserve failed for user %s: %s; "
                "running turn without quota (fail-open enabled)",
                runtime.session.id,
                user_id,
                error,
            )
            return None
        except Exception as error:
            wrapped = QuotaUnavailableError(
                f"quota reserve error: {type(error).__name__}: {error}",
                status=0,
                code="QUOTA_CLIENT_ERROR",
                detail=str(error),
            )
            if not getattr(config, "fail_open", False):
                log.warning(
                    "session %s: quota reserve error for user %s: %r; "
                    "failing closed",
                    runtime.session.id,
                    user_id,
                    error,
                )
                raise wrapped from error
            log.warning(
                "session %s: quota reserve error for user %s: %r; "
                "running turn without quota (fail-open enabled)",
                runtime.session.id,
                user_id,
                error,
            )
            return None
        return QuotaTurn(
            quota,
            user_id=user_id,
            session_id=runtime.session.id,
            turn_number=turn_number,
            client_message_id=reserve_key,
            reservation=reservation,
            provider=getattr(runtime.model, "provider", None),
            model=getattr(runtime.model, "model", None),
            usage_base=usage_base,
            start_seq=start_seq,
        )

    def finish(
        self,
        runtime: Any,
        *,
        fallback_outcome: str = "ERROR",
        fallback_reason: str = "turn_not_started",
    ) -> None:
        if runtime.harness.quota is None:
            return
        turn = runtime._quota_turn
        if turn is None:
            return
        try:
            end_seq, events = runtime.session.snapshot()
        except Exception as error:
            log.warning(
                "session %s: failed to snapshot events for quota finish: %r",
                runtime.session.id,
                error,
            )
            end_seq, events = None, ()
        web_usage: dict[str, int] | None = None
        try:
            web_usage = snapshot_to_quota_usage(
                runtime.usage.delta(turn.usage_base)
            )
        except Exception as error:
            log.warning(
                "session %s: failed to compute web usage delta: %r",
                runtime.session.id,
                error,
            )
            web_usage = None
        turn.finish(
            events,
            web_usage,
            fallback_outcome=fallback_outcome,
            fallback_reason=fallback_reason,
            end_seq=end_seq,
        )

    def abort(
        self,
        runtime: Any,
        turn: Any,
        *,
        fallback_outcome: str,
        fallback_reason: str,
    ) -> None:
        try:
            seq, events = runtime.session.snapshot()
        except Exception:
            events = tuple(runtime.session.events)
            seq = (int(events[-1].seq) + 1) if events else 0
        start_seq = getattr(turn, "start_seq", None)
        end_seq = start_seq if start_seq is not None else seq
        turn.finish(
            events,
            None,
            fallback_outcome=fallback_outcome,
            fallback_reason=fallback_reason,
            end_seq=end_seq,
        )


__all__ = ["BookfriendTurnHooks", "TurnHooks"]
