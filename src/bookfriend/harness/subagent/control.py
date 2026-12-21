
from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable, Mapping

from ..llm.cancel import CancelReason
from ..llm.types import TextBlock
from ..tools import (
    TOOL_ABORTED,
    GenericCallView,
    GenericResultView,
    ToolDefinition,
    ToolOutput,
    ToolRegistry,
    ToolRuntimeError,
)
from .errors import SubagentError
from .names import ROOT_AGENT_NAME
from .runtime import SubagentRuntime
from .types import SubagentActivationSpec

WAIT_MIN_MS = 10_000
WAIT_MAX_MS = 3_600_000
WAIT_DEFAULT_MS = 30_000
DELEGATE_TIMEOUT_S = 30.0
CONTROL_TIMEOUT_S = 15.0
WAIT_TOOL_TIMEOUT_S = WAIT_MAX_MS / 1000 + 5.0


def _typed(call: Callable[[], Any]) -> Any:
    try:
        return call()
    except SubagentError as error:
        raise ToolRuntimeError(
            error.message, error.code, name="SubagentError"
        ) from error


def _render(text: str) -> Callable[[Mapping[str, Any], Any], tuple[TextBlock, ...]]:
    def render(_args: Mapping[str, Any], _value: Any) -> tuple[TextBlock, ...]:
        return (TextBlock(text),)

    return render


def _require_agent(context: Any, tool_name: str) -> Any:
    agent = getattr(context, "agent", None)
    if agent is None:
        raise ToolRuntimeError(
            f"{tool_name} requires a calling agent (exec.agent was undefined)",
            "TOOL_ERROR",
            name="ToolContextUnavailableError",
        )
    return agent


def register_delegate_tool(
    registry: ToolRegistry,
    runtime: SubagentRuntime,
    *,
    tool_name: str = "subagent",
    provider: str = "spawn",
) -> Callable[[], None]:

    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        parent = _require_agent(context, tool_name)
        prompt = args.get("prompt")
        if not isinstance(prompt, str) or not prompt:
            raise ToolRuntimeError("prompt must be a non-empty string")
        chosen_provider = str(args.get("backend") or provider)
        options = None
        model = args.get("model")
        reasoning = args.get("reasoning_effort")
        if model is not None or reasoning is not None:
            options = replace(
                parent.options,
                model=str(model) if model is not None else parent.options.model,
                reasoning_effort=(
                    str(reasoning)
                    if reasoning is not None
                    else parent.options.reasoning_effort
                ),
            )
        preset = args.get("agent_preset")
        activation = _typed(
            lambda: runtime.start_activation(
                SubagentActivationSpec(
                    label=str(args.get("description") or ""),
                    prompt=({"type": "text", "text": prompt},),
                    parent=parent,
                    provider=chosen_provider,
                    name=(
                        str(args["name"]) if args.get("name") is not None else None
                    ),
                    delivery="parent",
                    signal=context.cancel,
                    agent_options=options,
                    preset=str(preset) if preset is not None else None,
                )
            )
        )
        return {"kind": "activation", "name": activation.name}

    def present_call(args: Mapping[str, Any]) -> GenericCallView:
        description = str(args.get("description") or args.get("name") or "子代理")
        details: list[str] = []
        if args.get("name") is not None:
            details.append(f"名称：{args['name']}")
        if args.get("backend") is not None:
            details.append(f"方式：{args['backend']}")
        prompt = args.get("prompt")
        if isinstance(prompt, str) and prompt:
            details.append(f"任务：{prompt}")
        content = (TextBlock("\n".join(details)),) if details else ()
        return GenericCallView(
            title=f"委派：{description}",
            kind="other",
            content=content,
        )

    def present_result(_args: Mapping[str, Any], result: Any) -> GenericResultView | None:
        if result.is_error:
            return None
        value = result.value
        name = value.get("name") if isinstance(value, Mapping) else None
        text = f"子代理 {name} 已开始查证；进展见研究进展。" if name else "子代理已开始查证。"
        return GenericResultView(
            title=f"已派出：{name}" if name else "已派出子代理",
            content=(TextBlock(text),),
        )

    description = (
        "Start an independently managed subagent and immediately return "
        "its name. If you are still online when it finishes, the runtime "
        "automatically delivers its completion notice. Use `send_message` "
        "to steer it while running or continue its conversation after it "
        "finishes. Use backend `fork` to seed the child with your "
        "completed conversation prefix, or `spawn` for a fresh context. "
        "When only waiting for results remains, end your turn instead of "
        "sleeping or polling; the next result starts a new turn. "
        "Keep description short and prompt concise: state only the goal, "
        "scope, and expected evidence or output; the child already inherits "
        "shared context, so do not repeat it."
    )
    prompt_description = (
        "The task for the subagent. Keep it concise and focused on goal, "
        "scope, and expected output; do not repeat context the child already "
        "inherits."
    )
    return registry.register(
        ToolDefinition(
            name=tool_name,
            description=description,
            parameters={
                "type": "object",
                "properties": {
                    "description": {
                        "type": "string",
                        "description": "A short (3-5 word) description of the delegated task.",
                    },
                    "prompt": {
                        "type": "string",
                        "description": prompt_description,
                    },
                    "name": {
                        "type": "string",
                        "description": "Optional short name, lower-case letters, digits, and hyphens, "
                        "starting with a letter, at most 32 characters; lead is reserved.",
                    },
                    "backend": {
                        "type": "string",
                        "enum": ["spawn", "fork"],
                        "description": "spawn starts fresh; fork inherits your completed turns.",
                    },
                    "model": {
                        "type": "string",
                        "description": "Optional model id for the child.",
                    },
                    "reasoning_effort": {
                        "type": "string",
                        "description": "Optional reasoning effort for the child.",
                    },
                    "agent_preset": {
                        "type": "string",
                        "description": "Optional agent preset recorded on the child descriptor.",
                    },
                },
                "required": ["description", "prompt"],
                "additionalProperties": False,
            },
            output=ToolOutput(
                schema={
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "const": "activation"},
                        "name": {"type": "string"},
                    },
                    "required": ["kind", "name"],
                    "additionalProperties": False,
                },
                render=_render("started subagent"),
            ),
            execute=execute,
            present_call=present_call,
            present_result=present_result,
            timeout_s=DELEGATE_TIMEOUT_S,
        )
    )


def register_control_tools(
    registry: ToolRegistry, runtime: SubagentRuntime
) -> list[Callable[[], None]]:
    disposers: list[Callable[[], None]] = []

    def send_execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        sender = _require_agent(context, "send_message")
        message = args.get("message")
        if not isinstance(message, str) or not message:
            raise ToolRuntimeError("message must be a non-empty string")
        message_id = _typed(
            lambda: runtime.send_message(
                sender,
                str(args.get("agent") or ""),
                ({"type": "text", "text": message},),
                signal=context.cancel,
            )
        )
        return {"messageId": message_id}

    disposers.append(
        registry.register(
            ToolDefinition(
                name="send_message",
                description=(
                    "Send a message to another agent in your subagent tree. It "
                    "steers a running child at its next step and starts or resumes "
                    "an idle child."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "agent": {
                            "type": "string",
                            "description": "Target agent name or session id.",
                        },
                        "message": {"type": "string"},
                    },
                    "required": ["agent", "message"],
                    "additionalProperties": False,
                },
                output=ToolOutput(
                    schema={
                        "type": "object",
                        "properties": {"messageId": {"type": "string"}},
                        "required": ["messageId"],
                        "additionalProperties": False,
                    },
                    render=_render("message accepted"),
                ),
                execute=send_execute,
                timeout_s=DELEGATE_TIMEOUT_S,
            )
        )
    )

    def interrupt_execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        caller = _require_agent(context, "interrupt_agent")
        def stop() -> None:
            target_id = runtime.resolve_name(caller, str(args.get("agent") or ""))
            runtime.interrupt(
                target_id,
                {"kind": "ancestor", "agent": caller},
                signal=context.cancel,
            )

        _typed(stop)
        return {"accepted": True}

    disposers.append(
        registry.register(
            ToolDefinition(
                name="interrupt_agent",
                description=(
                    "Stop the current turn of a live descendant without disposing "
                    "its activation. Its queued input is kept."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "agent": {
                            "type": "string",
                            "description": "Target agent name or session id.",
                        }
                    },
                    "required": ["agent"],
                    "additionalProperties": False,
                },
                output=ToolOutput(
                    schema={
                        "type": "object",
                        "properties": {"accepted": {"type": "boolean"}},
                        "required": ["accepted"],
                        "additionalProperties": False,
                    },
                    render=_render("interrupt accepted"),
                ),
                execute=interrupt_execute,
                timeout_s=CONTROL_TIMEOUT_S,
            )
        )
    )

    def list_execute(_args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        caller = _require_agent(context, "list_agents")
        root = runtime.root_of(caller)
        members, diagnostics = runtime.list_descendants(root.id)
        capacity = runtime.capacity_of(caller)
        with runtime._lock:
            live = dict(runtime._agents)
        rows = [
            {
                "name": ROOT_AGENT_NAME,
                "status": "running" if root.status == "running" else "inactive",
                "description": "root agent",
            }
        ]
        for entry in members:
            agent = live.get(entry["id"])
            rows.append(
                {
                    "name": entry["path"] or entry["id"],
                    "status": (
                        "running"
                        if agent is not None and agent.status == "running"
                        else "inactive"
                    ),
                    "description": entry["label"],
                }
            )
        for diagnostic in diagnostics:
            rows.append(
                {
                    "name": diagnostic["id"],
                    "status": diagnostic["reason"],
                }
            )
        return {
            "running": capacity.running,
            "limit": capacity.limit,
            "agents": rows,
        }

    disposers.append(
        registry.register(
            ToolDefinition(
                name="list_agents",
                description=(
                    "List this subagent tree's agents with running/inactive status "
                    "and the tree's concurrency capacity."
                ),
                parameters={
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
                output=ToolOutput(
                    schema={
                        "type": "object",
                        "properties": {
                            "running": {"type": "integer"},
                            "limit": {"type": "integer"},
                            "agents": {"type": "array"},
                        },
                        "required": ["running", "limit", "agents"],
                        "additionalProperties": False,
                    },
                    render=_render("agent tree"),
                ),
                execute=list_execute,
                timeout_s=CONTROL_TIMEOUT_S,
            )
        )
    )

    def wait_execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        caller = _require_agent(context, "wait_agent")
        timeout = args.get("timeout_ms")
        if timeout is None:
            timeout_ms = WAIT_DEFAULT_MS
        elif (
            isinstance(timeout, bool)
            or not isinstance(timeout, int)
            or timeout < WAIT_MIN_MS
            or timeout > WAIT_MAX_MS
        ):
            raise ToolRuntimeError(
                f"timeout_ms must be an integer from {WAIT_MIN_MS} through {WAIT_MAX_MS}",
                "INVALID_ARGS",
            )
        else:
            timeout_ms = timeout
        try:
            timed_out = runtime.wait_for_input(
                caller,
                timeout_ms=timeout_ms,
                root_call_id=context.call_id,
                signal=context.cancel,
            )
        except TimeoutError:
            if (
                context.cancel.cancelled
                and context.cancel.reason is not CancelReason.DEADLINE
            ):
                raise ToolRuntimeError(
                    "wait_agent was cancelled", TOOL_ABORTED
                ) from None
            raise
        return {"timedOut": timed_out}

    disposers.append(
        registry.register(
            ToolDefinition(
                name="wait_agent",
                description=(
                    "Wait for input at your next step, including agent messages, "
                    "completion notifications, and user steering. Returns "
                    "immediately if new input is pending. `timedOut: false` means "
                    "new input is pending."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "timeout_ms": {
                            "type": "integer",
                            "description": f"Wait duration {WAIT_MIN_MS} through {WAIT_MAX_MS}; defaults to {WAIT_DEFAULT_MS}.",
                        }
                    },
                    "additionalProperties": False,
                },
                output=ToolOutput(
                    schema={
                        "type": "object",
                        "properties": {"timedOut": {"type": "boolean"}},
                        "required": ["timedOut"],
                        "additionalProperties": False,
                    },
                    render=_render("wait finished"),
                ),
                execute=wait_execute,
                concurrency_safe=lambda _args: False,
                timeout_s=WAIT_TOOL_TIMEOUT_S,
            )
        )
    )

    return disposers


def register_subagent_tools(
    registry: ToolRegistry,
    runtime: SubagentRuntime,
    *,
    tool_name: str = "subagent",
    provider: str = "spawn",
) -> list[Callable[[], None]]:
    disposers = [
        register_delegate_tool(
            registry, runtime, tool_name=tool_name, provider=provider
        )
    ]
    disposers.extend(register_control_tools(registry, runtime))
    return disposers


__all__ = [
    "WAIT_DEFAULT_MS",
    "WAIT_MAX_MS",
    "WAIT_MIN_MS",
    "register_control_tools",
    "register_delegate_tool",
    "register_subagent_tools",
]
