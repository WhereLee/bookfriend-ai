from __future__ import annotations

from bookfriend.harness.api import HarnessSessionService
from bookfriend.harness.session import Session, SessionHeader


def contract_session() -> Session:
    session = Session(SessionHeader(id="contract-session", created_at=0))
    session.append("turn/start", {"turn": 1}, time=0)
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "Hello contract"}]},
        time=0,
    )
    session.append(
        "assistant/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "Hi"}],
                "source": {"kind": "model", "provider": "p", "model": "m"},
            },
            "stream": [],
        },
        time=0,
    )
    session.append(
        "ask/request",
        {"question": "Continue?", "options": ["yes", "no"]},
        time=0,
    )
    return session


def live_session(session_id: str = "s1") -> Session:
    session = Session(SessionHeader(id=session_id, created_at=0))
    session.append("turn/start", {"turn": 1})
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "hello"}]},
    )
    return session


def service_with(session: Session | None = None) -> HarnessSessionService:
    service = HarnessSessionService()
    service.register(session or live_session())
    return service


def client_snapshot(
    seq: int,
    transcript: list | None = None,
    session_list: dict | None = None,
    generation_id: str = "srv",
) -> dict:
    return {
        "contractVersion": 1,
        "sessionId": generation_id,
        "seq": seq,
        "header": {"id": generation_id},
        "projections": {
            "transcript": {
                "key": "transcript",
                "stateVersion": 2,
                "viewSchema": "transcript.v2",
                "value": transcript if transcript is not None else [],
            },
            "sessionList": {
                "key": "sessionList",
                "stateVersion": 1,
                "viewSchema": "sessionList.v1",
                "value": session_list if session_list is not None else {},
            },
            "activeTurn": {
                "key": "activeTurn",
                "stateVersion": 1,
                "viewSchema": "activeTurn.v1",
                "value": None,
            },
            "latestTurn": {
                "key": "latestTurn",
                "stateVersion": 1,
                "viewSchema": "latestTurn.v1",
                "value": None,
            },
            "pendingAsk": {
                "key": "pendingAsk",
                "stateVersion": 1,
                "viewSchema": "pendingAsk.v1",
                "value": None,
            },
        },
    }
