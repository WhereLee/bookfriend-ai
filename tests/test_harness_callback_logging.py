from __future__ import annotations

import logging

from bookfriend.harness.agent.inbox import AgentInbox, new_user_message
from bookfriend.harness.api.controller import HarnessSessionService
from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.session import Session, SessionHeader


def _session(session_id: str = "s1") -> Session:
    return Session(SessionHeader(id=session_id, created_at=1))


def test_session_listener_failure_is_logged_and_append_succeeds(caplog) -> None:
    session = _session()
    seen: list[int] = []

    def broken(_events) -> None:
        raise RuntimeError("listener exploded")

    session.add_listener(broken)
    session.add_listener(lambda events: seen.append(len(events)))
    with caplog.at_level(logging.WARNING):
        event = session.append("turn/start", {"turn": 0})
    assert event.seq == 0
    assert seen == [1]
    records = [
        record
        for record in caplog.records
        if "session s1 listener failed" in record.getMessage()
    ]
    assert len(records) == 1
    assert records[0].exc_info is not None


def test_session_service_listener_failure_is_logged_and_isolated(
    caplog,
) -> None:
    service = HarnessSessionService()
    session = _session("svc")
    service.register(session)
    seen: list[str] = []

    def broken(_session_id: str) -> None:
        raise RuntimeError("observer exploded")

    service.subscribe(broken)
    service.subscribe(seen.append)
    with caplog.at_level(logging.WARNING):
        session.append("turn/start", {"turn": 0})
    assert seen == ["svc"]
    assert any(
        "session service listener (svc) failed" in record.getMessage()
        for record in caplog.records
    )


def test_cancel_callback_failure_is_logged_and_other_callbacks_still_run(
    caplog,
) -> None:
    token = CancelToken()
    seen: list[str] = []

    def broken() -> None:
        raise RuntimeError("watcher exploded")

    token.add_callback(broken)
    token.add_callback(lambda: seen.append("ok"))
    with caplog.at_level(logging.WARNING):
        token.cancel()
    assert token.cancelled
    assert seen == ["ok"]
    assert any(
        "cancel token callback failed" in record.getMessage()
        for record in caplog.records
    )

    already = CancelToken()
    already.cancel()
    with caplog.at_level(logging.WARNING):
        remove = already.add_callback(broken)
    remove()
    assert sum(
        "cancel token callback failed" in record.getMessage()
        for record in caplog.records
    ) >= 2


def test_inbox_claim_listener_failure_is_logged_and_claim_succeeds(
    caplog,
) -> None:
    inbox = AgentInbox(_session("inbox"))
    inbox.append("next-turn", new_user_message("hi", message_id="m1"))

    def broken(_claimed) -> None:
        raise RuntimeError("claim listener exploded")

    inbox.set_claim_listener(broken)
    with caplog.at_level(logging.WARNING):
        claimed = inbox.claim("next-turn", 1)
    assert [message["id"] for message in claimed] == ["m1"]
    assert any(
        "inbox claim listener failed" in record.getMessage()
        for record in caplog.records
    )


def test_return_claims_error_listener_failure_is_logged_and_contained(
    caplog, monkeypatch
) -> None:
    from bookfriend.harness.agent import AgentLoop, AgentOptions
    from bookfriend.harness.llm.runtime import LlmRuntime
    from bookfriend.harness.tools import ToolRegistry

    seen: list[BaseException] = []

    def broken_listener(error: BaseException) -> None:
        seen.append(error)
        raise RuntimeError("error listener exploded")

    loop = AgentLoop(
        llm=LlmRuntime(),
        tool_registry=ToolRegistry(),
        error_listener=broken_listener,
    )
    agent = loop.create(_session("claims"), AgentOptions("p", "m")).agent

    def broken_return_claims() -> None:
        raise RuntimeError("inbox return exploded")

    monkeypatch.setattr(agent.inbox, "return_claims", broken_return_claims)
    with caplog.at_level(logging.WARNING):
        agent._return_claims()
    assert len(seen) == 1
    assert "inbox return exploded" in str(seen[0])
    records = [
        record
        for record in caplog.records
        if "agent error listener failed" in record.getMessage()
    ]
    assert len(records) == 1
    assert records[0].exc_info is not None


def test_mux_sender_failure_is_logged(caplog) -> None:
    import asyncio

    from starlette.websockets import WebSocketDisconnect

    from bookfriend.harness.api import HarnessSessionService
    from bookfriend.harness.api.fastapi import create_router

    service = HarnessSessionService()
    service.register(_session("mux-sender"))
    router = create_router(service)
    endpoint = next(
        route.endpoint
        for route in router.routes
        if getattr(route, "path", "") == "/api/remote.mux"
    )

    class BrokenSenderSocket:
        def __init__(self) -> None:
            self.received = 0

        async def accept(self) -> None:
            return None

        async def receive_json(self) -> dict:
            if self.received == 0:
                self.received += 1
                return {
                    "type": "open",
                    "streamId": "st1",
                    "sessionId": "mux-sender",
                }
            raise WebSocketDisconnect()

        async def send_json(self, _item: dict) -> None:
            raise RuntimeError("socket send exploded")

        async def close(self) -> None:
            return None

    with caplog.at_level(logging.WARNING):
        asyncio.run(endpoint(BrokenSenderSocket()))
    records = [
        record
        for record in caplog.records
        if "mux sender failed" in record.getMessage()
    ]
    assert len(records) == 1
    assert records[0].exc_info is not None
