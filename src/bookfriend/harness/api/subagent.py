
from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ..agent.loop import Agent
from ..subagent import SubagentError, SubagentRuntime
from .controller import HarnessSessionService, ServiceError
from .principal import Principal, principal_is_owner

Authorizer = Callable[[str, str, str], bool]
_log = logging.getLogger(__name__)

_STATUS_BY_CODE = {
    "NOT_FOUND": 404,
    "NOT_CONFIGURED": 404,
    "AGENT_NAME_NOT_FOUND": 404,
    "UNAUTHORIZED": 403,
    "ACTIVATION_CLOSING": 409,
    "INPUT_CLOSED": 409,
    "NOT_RESUMABLE": 409,
    "INVALID_ARGS": 400,
    "UNKNOWN_PROVIDER": 400,
    "DEPTH_EXCEEDED": 400,
    "ACTIVATION_LIMIT_REACHED": 429,
}


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status, content={"error": {"code": code, "message": message}}
    )


def tree_authorizer(parent_of: Callable[[str], str | None]) -> Authorizer:

    def authorize(
        principal: str | Principal, resource: str, _action: str
    ) -> bool:
        if not principal_is_owner(principal):
            return False
        prefix = "session:"
        if not resource.startswith(prefix):
            return False
        session_id: str | None = resource[len(prefix) :]
        seen: set[str] = set()
        try:
            while session_id is not None and session_id not in seen:
                seen.add(session_id)
                session_id = parent_of(session_id)
        except KeyError:
            return False
        return session_id is None

    return authorize


class SubagentControlService:

    def __init__(
        self,
        runtime: SubagentRuntime,
        service: HarnessSessionService,
    ) -> None:
        self.runtime = runtime
        self.service = service
        self._lock = threading.RLock()
        self._roots: dict[str, Agent] = {}
        self._unsubscribe = runtime.add_session_listener(self._register_child)
        self._closed = False

    def _register_child(self, session) -> None:
        if self._closed:
            return
        self.service.register(session)

    def bind_root(self, session_id: str, agent: Agent) -> None:
        with self._lock:
            self._roots[session_id] = agent

    def unbind_root(self, session_id: str) -> None:
        with self._lock:
            self._roots.pop(session_id, None)

    def close(self) -> None:
        self._closed = True
        self._unsubscribe()

    def _root(self, session_id: str) -> Agent:
        with self._lock:
            agent = self._roots.get(session_id)
        if agent is None:
            raise ServiceError(
                "NOT_FOUND", f"unknown subagent root session: {session_id}"
            )
        return agent

    def _run_view(self, child_id: str) -> dict[str, Any] | None:
        try:
            snapshot = self.service.snapshot(child_id)
        except ServiceError:
            return None
        entry = snapshot.get("projections", {}).get("subagentRun")
        if not isinstance(entry, dict):
            return None
        value = entry.get("value")
        return value if isinstance(value, dict) else None

    def _lineage(self, root: Agent, child_id: str) -> set[str]:
        members, _diagnostics = self.runtime.list_descendants(root.id)
        return {entry["id"] for entry in members}

    def list_view(self, session_id: str) -> dict[str, Any]:
        root = self._root(session_id)
        members, diagnostics = self.runtime.list_descendants(root.id)
        capacity = self.runtime.capacity_of(root)
        agents = []
        for entry in members:
            live = self.runtime.live_agent(entry["id"])
            run = self._run_view(entry["id"])
            running = live is not None and live.status == "running"
            orphaned = (
                run is not None
                and run.get("status") == "aborted"
                and str(run.get("diagnostic") or "").startswith("orphaned")
            )
            agents.append(
                {
                    "name": entry["path"] or entry["id"],
                    "path": entry["path"],
                    "childId": entry["id"],
                    "label": entry["label"],
                    "status": "running" if running else "inactive",
                    "activationStatus": (
                        "live"
                        if live is not None
                        else ("orphaned" if orphaned else "settled")
                    ),
                    "stopReason": None if run is None else run.get("stopReason"),
                }
            )
        return {
            "running": capacity.running,
            "limit": capacity.limit,
            "agents": agents,
            "diagnostics": list(diagnostics),
        }

    def prompt(
        self, session_id: str, agent: str, message: str, delivery: str
    ) -> dict[str, Any]:
        if not isinstance(agent, str) or not agent:
            raise ServiceError("INVALID_ARGS", "agent must be a non-empty string")
        if not isinstance(message, str) or not message:
            raise ServiceError("INVALID_ARGS", "message must be a non-empty string")
        if delivery not in {"steer", "queue"}:
            raise ServiceError(
                "INVALID_ARGS", "delivery must be 'steer' or 'queue'"
            )
        root = self._root(session_id)
        message_id = self.runtime.send_message(
            root, agent, ({"type": "text", "text": message},), delivery=delivery
        )
        return {"messageId": message_id}

    def interrupt(self, session_id: str, agent: str) -> dict[str, Any]:
        if not isinstance(agent, str) or not agent:
            raise ServiceError("INVALID_ARGS", "agent must be a non-empty string")
        root = self._root(session_id)
        target_id = self.runtime.resolve_name(root, agent)
        if target_id not in self._lineage(root, target_id):
            raise SubagentError(
                f'agent "{agent}" was not found in this subagent tree; '
                "use list_agents to see the names",
                "AGENT_NAME_NOT_FOUND",
            )
        self.runtime.interrupt(target_id, {"kind": "user"})
        return {"accepted": True}


class SubagentControlHub:

    def __init__(self, service: HarnessSessionService) -> None:
        self.service = service
        self._lock = threading.RLock()
        self._controls: dict[str, SubagentControlService] = {}

    def register(
        self, session_id: str, runtime: SubagentRuntime, root: Agent
    ) -> None:
        control = SubagentControlService(runtime, self.service)
        control.bind_root(session_id, root)
        with self._lock:
            previous = self._controls.get(session_id)
            self._controls[session_id] = control
        if previous is not None:
            previous.close()

    def unregister(self, session_id: str) -> None:
        with self._lock:
            control = self._controls.pop(session_id, None)
        if control is not None:
            control.close()

    def _control(self, session_id: str) -> SubagentControlService:
        with self._lock:
            control = self._controls.get(session_id)
        if control is None:
            raise ServiceError(
                "NOT_FOUND", f"unknown subagent root session: {session_id}"
            )
        return control

    def list_view(self, session_id: str) -> dict[str, Any]:
        return self._control(session_id).list_view(session_id)

    def prompt(
        self, session_id: str, agent: str, message: str, delivery: str
    ) -> dict[str, Any]:
        return self._control(session_id).prompt(
            session_id, agent, message, delivery
        )

    def interrupt(self, session_id: str, agent: str) -> dict[str, Any]:
        return self._control(session_id).interrupt(session_id, agent)


def register_subagent_routes(
    router: APIRouter,
    control: SubagentControlService | None,
    service: HarnessSessionService,
    http_principal: str,
) -> None:
    def check(session_id: str, action: str) -> JSONResponse | None:
        if not service.authorize(http_principal, session_id, action):
            return _error(403, "ACCESS_DENIED", f"{action} access denied")
        if control is None:
            return _error(
                404,
                "NOT_CONFIGURED",
                "subagent control plane is not configured",
            )
        return None

    def failure(error: Exception) -> JSONResponse:
        if isinstance(error, ServiceError):
            code, message = error.code, error.message
        elif isinstance(error, SubagentError):
            code, message = error.code, error.message
        else:
            _log.exception("unhandled subagent control error")
            return _error(500, "INTERNAL", "subagent control failed")
        status = _STATUS_BY_CODE.get(code)
        if status is None:
            _log.warning("unmapped subagent error code: %s", code)
            return _error(500, "INTERNAL", message)
        return _error(status, code, message)

    @router.get("/api/harness/sessions/{session_id}/subagents")
    def subagent_list(session_id: str) -> JSONResponse:
        denied = check(session_id, "read")
        if denied is not None:
            return denied
        assert control is not None
        try:
            return JSONResponse(control.list_view(session_id))
        except Exception as error:
            return failure(error)

    @router.post("/api/harness/sessions/{session_id}/subagents/prompt")
    def subagent_prompt(session_id: str, payload: dict) -> JSONResponse:
        denied = check(session_id, "write")
        if denied is not None:
            return denied
        assert control is not None
        try:
            return JSONResponse(
                control.prompt(
                    session_id,
                    payload.get("agent"),
                    payload.get("message"),
                    payload.get("delivery", "steer"),
                )
            )
        except Exception as error:
            return failure(error)

    @router.post("/api/harness/sessions/{session_id}/subagents/interrupt")
    def subagent_interrupt(session_id: str, payload: dict) -> JSONResponse:
        denied = check(session_id, "write")
        if denied is not None:
            return denied
        assert control is not None
        try:
            return JSONResponse(control.interrupt(session_id, payload.get("agent")))
        except Exception as error:
            return failure(error)


__all__ = [
    "SubagentControlHub",
    "SubagentControlService",
    "register_subagent_routes",
    "tree_authorizer",
]
