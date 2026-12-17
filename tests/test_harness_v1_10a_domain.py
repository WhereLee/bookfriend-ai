from __future__ import annotations

import ast
import dataclasses
import gc
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from bookfriend.domains.novel.pack import (
    NOVEL_TOOL_SPECS,
    book_tool_schemas,
    build_novel_pack,
)
from bookfriend.domains.smoke import build_notes_pack
from bookfriend.harness.agent import AgentLoop, AgentOptions, new_user_message
from bookfriend.harness.llm import (
    BlockStart,
    FinishChunk,
    GenerateOptions,
    LlmAdapter,
    LlmProviderInfo,
    LlmResolvedModelInfo,
    LlmRuntime,
    Stop,
    TextDelta,
    TokenUsage,
    UsageChunk,
)
from bookfriend.harness.context import PromptContext, PromptSection, SystemPrompt
from bookfriend.harness.domain import (
    DomainCompositionError,
    DomainPack,
    DomainPackRegistry,
    DomainPolicies,
)
from bookfriend.harness.session import Session, SessionHeader
from bookfriend.harness.tools import (
    ToolCompositionError,
    ToolDefinition,
    ToolGuidance,
    ToolOutput,
    ToolRegistry,
)
from bookfriend.tools import BOOK_TOOL_SCHEMAS, BookTools


def make_tool(
    name: str,
    execute: Any = None,
    guidance: ToolGuidance | None = None,
) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description=f"{name} tool",
        parameters={"type": "object", "properties": {}},
        output=ToolOutput(schema={"type": "object"}, render=lambda _args, _value: ()),
        execute=execute or (lambda _args, _ctx: {"ok": True}),
        guidance=guidance,
    )


def make_session() -> Session:
    return Session(SessionHeader(id="v1-10a", created_at=0))


class TextAdapter(LlmAdapter):
    def __init__(self, text: str = "done") -> None:
        self.text = text

    def provider_info(self, provider: str) -> LlmProviderInfo:
        return LlmProviderInfo(id=provider, name="scripted")

    def resolve_model(self, provider: str, model: str, cancel: Any = None) -> LlmResolvedModelInfo:
        return LlmResolvedModelInfo(
            provider=provider,
            id=model,
            name=model,
            context_window=128_000,
            default_max_tokens=1024,
        )

    def stream(self, options: GenerateOptions):
        yield from [
            BlockStart(index=0, block_type="text"),
            TextDelta(index=0, text=self.text),
            UsageChunk(TokenUsage(input_tokens=2, output_tokens=1)),
            FinishChunk(Stop()),
        ]


def test_pack_and_policy_validation() -> None:
    with pytest.raises(ValueError):
        DomainPack(id="")
    with pytest.raises(ValueError):
        DomainPack(id="x", tools=(make_tool("a"), make_tool("a")))
    with pytest.raises(ValueError):
        DomainPack(
            id="x",
            prompt_sections=(
                PromptSection("s", "one"),
                PromptSection("s", "two"),
            ),
        )
    with pytest.raises(ValueError):
        DomainPack(
            id="x",
            tools=(make_tool("a", guidance=ToolGuidance("g", section="s")),),
            prompt_sections=(PromptSection("s", "text"),),
        )
    with pytest.raises(ValueError):
        DomainPolicies()
    with pytest.raises(ValueError):
        DomainPolicies(tool_allow=())
    with pytest.raises(ValueError):
        DomainPolicies(tool_order=("",))
    with pytest.raises(ValueError):
        DomainPolicies(tool_order=("a", "a"))


def test_registry_rejects_duplicate_ids() -> None:
    registry = DomainPackRegistry()
    registry.register(DomainPack(id="a"))
    with pytest.raises(DomainCompositionError):
        registry.register(DomainPack(id="a"))


def test_mount_registers_tools_sections_contexts_guidance_and_unmounts() -> None:
    pack = DomainPack(
        id="demo",
        tools=(
            make_tool("second"),
            make_tool("first", guidance=ToolGuidance("Guide first.", order=3)),
        ),
        prompt_sections=(PromptSection("demo-domain", "Demo domain text.", order=20),),
        prompt_contexts=(
            PromptContext(
                name="demo-session",
                text=lambda ctx: f"session={ctx.session.id}",
                order=20,
            ),
        ),
        policies=DomainPolicies(tool_order=("first", "second")),
    )
    registry = DomainPackRegistry()
    registry.register(pack)
    tools = ToolRegistry()
    prompt = SystemPrompt(default_text="BASE")
    unmount = registry.mount(tools=tools, prompt=prompt)

    assert [tool.name for tool in tools.get_all()] == ["second", "first"]
    assert set(prompt.section_names()) == {"base", "tool:first", "demo-domain"}
    assert prompt.context_names() == ("demo-session",)
    assembly = prompt.assemble(
        session=make_session(),
        turn=1,
        step=1,
        tools=tools.model_schemas(),
    )
    assert [tool.name for tool in assembly.tools] == ["first", "second"]
    assert any("Demo domain text." in str(section["text"]) for section in assembly.sections)
    assert ("demo-session", "session=v1-10a") in assembly.contexts

    unmount()
    unmount()
    assert tools.get_all() == ()
    assert prompt.section_names() == ("base",)
    assert prompt.context_names() == ()
    assembly = prompt.assemble(
        session=make_session(),
        turn=1,
        step=1,
        tools=(),
    )
    assert [section["name"] for section in assembly.sections] == ["base"]


def test_mount_applies_allow_and_deny_masks() -> None:
    def mounted_names(policies: DomainPolicies) -> list[str]:
        registry = DomainPackRegistry()
        registry.register(
            DomainPack(
                id="masked",
                tools=(make_tool("a"), make_tool("b"), make_tool("c")),
                policies=policies,
            )
        )
        tools = ToolRegistry()
        registry.mount(tools=tools)
        return [tool.name for tool in tools.get_all()]

    assert mounted_names(DomainPolicies(tool_deny=("b",))) == ["a", "c"]
    assert mounted_names(DomainPolicies(tool_allow=("a",))) == ["a"]
    assert mounted_names(DomainPolicies(tool_allow=("a", "c"), tool_deny=("c",))) == ["a"]
    assert mounted_names(DomainPolicies(tool_deny=("ghost",))) == ["a", "b", "c"]


def test_mount_rejects_unknown_references_and_ambiguous_policies() -> None:
    def mount(*packs: DomainPack, base: ToolRegistry | None = None) -> None:
        registry = DomainPackRegistry()
        for pack in packs:
            registry.register(pack)
        registry.mount(tools=base or ToolRegistry(), prompt=SystemPrompt())

    with pytest.raises(DomainCompositionError):
        mount(
            DomainPack(
                id="a",
                tools=(make_tool("x"),),
                policies=DomainPolicies(tool_allow=("ghost",)),
            )
        )
    with pytest.raises(DomainCompositionError):
        mount(
            DomainPack(
                id="a",
                tools=(make_tool("x"),),
                policies=DomainPolicies(tool_order=("ghost",)),
            )
        )
    base = ToolRegistry()
    base.register(make_tool("base-tool"))
    with pytest.raises(DomainCompositionError):
        mount(
            DomainPack(
                id="a",
                tools=(make_tool("x"),),
                policies=DomainPolicies(tool_deny=("base-tool",)),
            ),
            base=base,
        )
    with pytest.raises(DomainCompositionError):
        mount(
            DomainPack(
                id="a",
                tools=(make_tool("x"),),
                policies=DomainPolicies(tool_allow=("x",)),
            ),
            DomainPack(
                id="b",
                tools=(make_tool("y"),),
                policies=DomainPolicies(tool_allow=("y",)),
            ),
        )
    with pytest.raises(DomainCompositionError):
        mount(
            DomainPack(
                id="a",
                tools=(make_tool("x"),),
                policies=DomainPolicies(tool_order=("x",)),
            ),
            DomainPack(
                id="b",
                tools=(make_tool("y"),),
                policies=DomainPolicies(tool_order=("y",)),
            ),
        )


def test_mount_rejects_tool_and_prompt_conflicts() -> None:
    registry = DomainPackRegistry()
    registry.register(DomainPack(id="a", tools=(make_tool("x"),)))
    base = ToolRegistry()
    base.register(make_tool("x"))
    with pytest.raises(ToolCompositionError):
        registry.mount(tools=base)

    duplicate_tools = DomainPackRegistry()
    duplicate_tools.register(DomainPack(id="a", tools=(make_tool("x"),)))
    duplicate_tools.register(DomainPack(id="b", tools=(make_tool("x"),)))
    with pytest.raises(ToolCompositionError):
        duplicate_tools.mount(tools=ToolRegistry())

    prompts = DomainPackRegistry()
    prompts.register(
        DomainPack(
            id="a",
            prompt_sections=(PromptSection("shared", "a"),),
        )
    )
    prompts.register(
        DomainPack(
            id="b",
            prompt_sections=(PromptSection("shared", "b"),),
        )
    )
    with pytest.raises(DomainCompositionError):
        prompts.mount(tools=ToolRegistry(), prompt=SystemPrompt())

    surface = SystemPrompt(default_text="BASE")
    surface.section("existing", "text")
    conflict = DomainPackRegistry()
    conflict.register(
        DomainPack(
            id="a",
            prompt_sections=(PromptSection("existing", "a"),),
        )
    )
    with pytest.raises(DomainCompositionError):
        conflict.mount(tools=ToolRegistry(), prompt=surface)


def test_mount_requires_prompt_surface_for_prompt_material() -> None:
    registry = DomainPackRegistry()
    registry.register(
        DomainPack(
            id="a",
            tools=(make_tool("x"),),
            prompt_sections=(PromptSection("domain", "text"),),
        )
    )
    with pytest.raises(DomainCompositionError):
        registry.mount(tools=ToolRegistry())

    order_only = DomainPackRegistry()
    order_only.register(
        DomainPack(
            id="b",
            tools=(make_tool("y"),),
            policies=DomainPolicies(tool_order=("y",)),
        )
    )
    with pytest.raises(DomainCompositionError):
        order_only.mount(tools=ToolRegistry())

    tools_only = DomainPackRegistry()
    tools_only.register(DomainPack(id="c", tools=(make_tool("z"),)))
    mounted = ToolRegistry()
    tools_only.mount(tools=mounted)
    assert [tool.name for tool in mounted.get_all()] == ["z"]


def test_mount_rolls_back_when_late_registration_fails(monkeypatch: Any) -> None:
    registry = DomainPackRegistry()
    registry.register(
        DomainPack(
            id="a",
            tools=(make_tool("x"),),
            prompt_sections=(PromptSection("domain", "text"),),
            policies=DomainPolicies(tool_order=("x",)),
        )
    )
    tools = ToolRegistry()
    prompt = SystemPrompt(default_text="BASE")

    def boom(_names: Any) -> Any:
        raise RuntimeError("tool_order failed")

    monkeypatch.setattr(prompt, "tool_order", boom)
    with pytest.raises(RuntimeError):
        registry.mount(tools=tools, prompt=prompt)
    assert tools.get_all() == ()
    assert prompt.section_names() == ("base",)


def test_unmount_restores_previous_tool_order() -> None:
    prompt = SystemPrompt(default_text="BASE")
    x, y = make_tool("x"), make_tool("y")
    prompt.tool_order(["y", "x"])
    registry = DomainPackRegistry()
    registry.register(
        DomainPack(
            id="a",
            tools=(x, y),
            policies=DomainPolicies(tool_order=("x", "y")),
        )
    )
    schemas = (x.tool_schema(), y.tool_schema())
    mounted = registry.mount(tools=ToolRegistry(), prompt=prompt)
    assert [tool.name for tool in prompt.assemble(
        session=make_session(), turn=1, step=1, tools=schemas
    ).tools] == ["x", "y"]
    mounted()
    assert [tool.name for tool in prompt.assemble(
        session=make_session(), turn=1, step=1, tools=schemas
    ).tools] == ["y", "x"]


def test_tool_order_tolerates_filtered_known_tools() -> None:
    prompt = SystemPrompt(default_text="BASE")
    a = make_tool("a")
    prompt.tool_order(["b", "a"])
    with pytest.raises(ValueError):
        prompt.assemble(
            session=make_session(), turn=1, step=1, tools=(a.tool_schema(),)
        )
    assembly = prompt.assemble(
        session=make_session(),
        turn=1,
        step=1,
        tools=(a.tool_schema(),),
        known_names=("a", "b"),
    )
    assert [tool.name for tool in assembly.tools] == ["a"]


def test_tool_order_rejects_duplicates_and_empty_names() -> None:
    prompt = SystemPrompt(default_text="BASE")
    with pytest.raises(ValueError):
        prompt.tool_order(["a", "a"])
    with pytest.raises(ValueError):
        prompt.tool_order([""])


def test_mount_refuses_a_second_mounted_tool_order() -> None:
    prompt = SystemPrompt(default_text="BASE")
    first = DomainPackRegistry()
    first.register(
        DomainPack(
            id="a",
            tools=(make_tool("x"),),
            policies=DomainPolicies(tool_order=("x",)),
        )
    )
    second = DomainPackRegistry()
    second.register(
        DomainPack(
            id="b",
            tools=(make_tool("y"),),
            policies=DomainPolicies(tool_order=("y",)),
        )
    )
    mounted = first.mount(tools=ToolRegistry(), prompt=prompt)
    with pytest.raises(DomainCompositionError):
        second.mount(tools=ToolRegistry(), prompt=prompt)
    mounted()
    second_unmount = second.mount(tools=ToolRegistry(), prompt=prompt)
    second_unmount()


def test_agent_loop_survives_a_tool_filter_with_tool_order() -> None:
    registry = DomainPackRegistry()
    registry.register(build_notes_pack())
    tools = ToolRegistry()
    prompt = SystemPrompt(default_text="You are a research assistant.")
    unmount = registry.mount(tools=tools, prompt=prompt)
    adapter = TextAdapter("Filtered tool order is harmless.")
    runtime = LlmRuntime()
    runtime.register_adapter(["scripted"], adapter)
    loop = AgentLoop(llm=runtime, tool_registry=tools, system_prompt=prompt)
    session = make_session()
    handle = loop.create(
        session,
        AgentOptions("scripted", "demo", tool_filter=("notes_list",)),
    )
    handle.agent.followup(new_user_message("list notes"))
    handle.agent.when_idle()
    unmount()
    assert session.events[-1].data["reason"] == {"kind": "completed"}


def test_failed_mount_releases_order_ownership(monkeypatch: Any) -> None:
    prompt = SystemPrompt(default_text="BASE")
    registry = DomainPackRegistry()
    registry.register(
        DomainPack(
            id="a",
            tools=(make_tool("x"),),
            prompt_sections=(PromptSection("domain", "text"),),
            policies=DomainPolicies(tool_order=("x",)),
        )
    )

    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("section registration failed")

    monkeypatch.setattr(prompt, "section", boom)
    with pytest.raises(RuntimeError):
        registry.mount(tools=ToolRegistry(), prompt=prompt)
    monkeypatch.undo()
    unmount = registry.mount(tools=ToolRegistry(), prompt=prompt)
    unmount()


def test_mount_rejects_conflicts_with_included_registries() -> None:
    inner = ToolRegistry()
    inner.register(make_tool("x"))
    base = ToolRegistry()
    base.include(inner)
    registry = DomainPackRegistry()
    registry.register(DomainPack(id="a", tools=(make_tool("x"),)))
    with pytest.raises(ToolCompositionError):
        registry.mount(tools=base)


def test_mount_requires_prompt_for_guidance_only_packs() -> None:
    pack = DomainPack(
        id="a",
        tools=(make_tool("x", guidance=ToolGuidance("Guide x.")),),
    )
    registry = DomainPackRegistry()
    registry.register(pack)
    with pytest.raises(DomainCompositionError):
        registry.mount(tools=ToolRegistry())
    prompt = SystemPrompt(default_text="BASE")
    unmount = registry.mount(tools=ToolRegistry(), prompt=prompt)
    assert "tool:x" in prompt.section_names()
    unmount()
    assert prompt.section_names() == ("base",)


def test_concurrent_order_mounts_admit_exactly_one() -> None:
    prompt = SystemPrompt(default_text="BASE")
    barrier = threading.Barrier(8)
    outcomes: list[str] = []
    lock = threading.Lock()
    mounts: list[Any] = []

    def worker() -> None:
        registry = DomainPackRegistry()
        registry.register(
            DomainPack(
                id="a",
                tools=(make_tool("x"),),
                policies=DomainPolicies(tool_order=("x",)),
            )
        )
        barrier.wait()
        try:
            mount = registry.mount(tools=ToolRegistry(), prompt=prompt)
        except DomainCompositionError:
            with lock:
                outcomes.append("denied")
        else:
            with lock:
                outcomes.append("mounted")
                mounts.append(mount)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes.count("mounted") == 1
    assert outcomes.count("denied") == 7
    mounts[0]()
    registry = DomainPackRegistry()
    registry.register(
        DomainPack(
            id="b",
            tools=(make_tool("y"),),
            policies=DomainPolicies(tool_order=("y",)),
        )
    )
    registry.mount(tools=ToolRegistry(), prompt=prompt)()


def test_order_ownership_check_is_serialized(monkeypatch: Any) -> None:
    import bookfriend.harness.domain.registry as registry_module

    original = registry_module._order_owner
    state = {"active": False, "overlap": False}

    def slow_owner(prompt: Any) -> Any:
        if state["active"]:
            state["overlap"] = True
        state["active"] = True
        try:
            time.sleep(0.03)
            return original(prompt)
        finally:
            state["active"] = False

    monkeypatch.setattr(registry_module, "_order_owner", slow_owner)
    prompt = SystemPrompt(default_text="BASE")
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    mounts: list[Any] = []
    lock = threading.Lock()

    def worker() -> None:
        registry = DomainPackRegistry()
        registry.register(
            DomainPack(
                id="a",
                tools=(make_tool("x"),),
                policies=DomainPolicies(tool_order=("x",)),
            )
        )
        barrier.wait()
        try:
            mount = registry.mount(tools=ToolRegistry(), prompt=prompt)
        except DomainCompositionError:
            with lock:
                outcomes.append("denied")
        else:
            with lock:
                outcomes.append("mounted")
                mounts.append(mount)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["denied", "mounted"]
    assert state["overlap"] is False
    for mount in mounts:
        mount()


def test_order_ownership_is_released_when_prompt_is_gone() -> None:
    import bookfriend.harness.domain.registry as registry_module

    prompt = SystemPrompt(default_text="BASE")
    registry = DomainPackRegistry()
    registry.register(
        DomainPack(
            id="a",
            tools=(make_tool("x"),),
            policies=DomainPolicies(tool_order=("x",)),
        )
    )
    mount = registry.mount(tools=ToolRegistry(), prompt=prompt)
    key = id(prompt)
    assert key in registry_module._order_owners
    del mount, prompt
    gc.collect()
    assert key not in registry_module._order_owners


def test_mount_rejects_context_name_conflicts() -> None:
    cross_pack = DomainPackRegistry()
    cross_pack.register(
        DomainPack(
            id="a",
            prompt_contexts=(PromptContext(name="shared", text="a", order=0),),
        )
    )
    cross_pack.register(
        DomainPack(
            id="b",
            prompt_contexts=(PromptContext(name="shared", text="b", order=0),),
        )
    )
    with pytest.raises(DomainCompositionError):
        cross_pack.mount(tools=ToolRegistry(), prompt=SystemPrompt())

    surface = SystemPrompt(default_text="BASE")
    surface.context("existing", "text")
    conflict = DomainPackRegistry()
    conflict.register(
        DomainPack(
            id="a",
            prompt_contexts=(PromptContext(name="existing", text="a", order=0),),
        )
    )
    with pytest.raises(DomainCompositionError):
        conflict.mount(tools=ToolRegistry(), prompt=surface)


def test_only_selection_rejects_empty_and_non_sequences() -> None:
    registry = DomainPackRegistry()
    registry.register(DomainPack(id="a"))
    with pytest.raises(DomainCompositionError):
        registry.mount(tools=ToolRegistry(), only=[])
    with pytest.raises(TypeError):
        registry.mount(tools=ToolRegistry(), only="a")


def test_book_tool_schemas_do_not_alias_pack_specs() -> None:
    schemas = book_tool_schemas()
    schemas[0]["function"]["parameters"].setdefault("properties", {})[
        "injected"
    ] = {"type": "string"}
    assert "injected" not in NOVEL_TOOL_SPECS[0].parameters.get("properties", {})


def test_only_selects_packs_and_rejects_unknown_ids() -> None:
    registry = DomainPackRegistry()
    registry.register(DomainPack(id="a", order=2, tools=(make_tool("a-tool"),)))
    registry.register(DomainPack(id="b", order=1, tools=(make_tool("b-tool"),)))
    assert [pack.id for pack in registry.packs()] == ["b", "a"]
    tools = ToolRegistry()
    registry.mount(tools=tools, only=["b"])
    assert [tool.name for tool in tools.get_all()] == ["b-tool"]
    with pytest.raises(DomainCompositionError):
        registry.mount(tools=ToolRegistry(), only=["ghost"])


def test_smoke_pack_mounts_non_novel_composition() -> None:
    registry = DomainPackRegistry()
    registry.register(build_notes_pack())
    tools = ToolRegistry()
    prompt = SystemPrompt(default_text="BASE")
    unmount = registry.mount(tools=tools, prompt=prompt)
    assert [tool.name for tool in tools.get_all()] == [
        "notes_list",
        "notes_search",
        "notes_read",
    ]
    assert "notes_private" not in [tool.name for tool in tools.get_all()]
    assert "smoke-domain" in prompt.section_names()
    assert "tool:notes_search" in prompt.section_names()
    domain_section = next(
        section
        for section in prompt.assemble(
            session=make_session(), turn=1, step=1, tools=tools.model_schemas()
        ).sections
        if section["name"] == "smoke-domain"
    )
    assert "{{tools}}" not in str(domain_section["text"])
    assert "notes_list,notes_search,notes_read" in str(domain_section["text"])
    assert prompt.context_names() == ("smoke-session",)
    assembly = prompt.assemble(
        session=make_session(),
        turn=2,
        step=1,
        tools=tools.model_schemas(),
    )
    assert [tool.name for tool in assembly.tools] == [
        "notes_list",
        "notes_search",
        "notes_read",
    ]
    assert ("smoke-session", "domain=smoke session=v1-10a turn=2") in assembly.contexts
    unmount()
    assert tools.get_all() == ()
    assert prompt.section_names() == ("base",)


def test_smoke_tools_execute_with_schema_valid_outputs() -> None:
    from bookfriend.harness.tools import ToolRunContext
    from bookfriend.harness.tools.schema import validate_schema_value
    from bookfriend.harness.llm.cancel import CancelToken

    pack = build_notes_pack()
    definitions = {tool.name: tool for tool in pack.tools}
    ctx = ToolRunContext(
        call_id="c1",
        tool_name="notes_search",
        arguments={},
        cancel=CancelToken(),
    )
    listing = definitions["notes_list"].execute({}, ctx)
    search = definitions["notes_search"].execute({"query": "pendulum"}, ctx)
    note = definitions["notes_read"].execute({"id": "n2"}, ctx)
    for name, value in (
        ("notes_list", listing),
        ("notes_search", search),
        ("notes_read", note),
    ):
        assert list(validate_schema_value(definitions[name].output.schema, value)) == []
    assert search["matches"][0]["id"] == "n2"
    assert "Huygens" in note["text"]
    assert BOOK_TOOL_SCHEMAS[0]["function"]["name"] == "list_chapters"


def test_novel_pack_matches_production_schemas(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "on")

    class StubBook:
        title = "测试书"

    class StubHost:
        book = StubBook()
        web = None
        usage = None
        memory = None
        book_map = None
        knowledge = None
        research_runner = None
        profile_update = None
        search_max_hits = 24
        search_hit_cap = 200
        read_max_lines = 1000
        read_max_chars = 60000

    pack = build_novel_pack(StubHost())
    names = [tool.name for tool in pack.tools]
    schemas = book_tool_schemas()
    assert names == [spec.name for spec in NOVEL_TOOL_SPECS]
    assert [item["function"]["name"] for item in schemas] == names
    assert [item["function"]["description"] for item in schemas] == [
        spec.description for spec in NOVEL_TOOL_SPECS
    ]
    assert [item["function"]["parameters"] for item in schemas] == [
        spec.parameters for spec in NOVEL_TOOL_SPECS
    ]
    assert pack.policies is not None
    assert pack.policies.tool_order == tuple(names)
    registry = DomainPackRegistry()
    registry.register(pack)
    tools = ToolRegistry()
    prompt = SystemPrompt(default_text="BASE")
    unmount = registry.mount(tools=tools, prompt=prompt)
    assert [tool.name for tool in tools.get_all()] == names
    assert "novel-domain" in prompt.section_names()
    assert prompt.context_names() == ("novel-session",)
    unmount()


class StubBook:
    title = "测试书"

    def describe(self, *, start: int = 1, limit: int = 80) -> dict[str, Any]:
        return {
            "book": self.title,
            "chapters": [{"seq": 1, "title": "开端", "chars": 10}],
            "total_chapters": 1,
            "start": start,
            "returned": 1,
            "truncated": False,
        }

    def search(self, pattern: str, max_hits: int = 60, chapter: Any = None) -> dict[str, Any]:
        return {
            "pattern": pattern,
            "total": 1,
            "hits": [
                {
                    "chapter": 1,
                    "title": "开端",
                    "line": 1,
                    "read_hint": {"chapter": 1, "line": 1, "start": 1, "end": 2},
                    "text": "张三走进房间。",
                }
            ],
            "truncated": False,
            "order": "relevance",
        }

    def read(self, seq: int, **kwargs: Any) -> dict[str, Any]:
        return {
            "chapter": seq,
            "title": "开端",
            "start": kwargs.get("start", 1),
            "end": 1,
            "requested_end": kwargs.get("end"),
            "total_lines": 1,
            "truncated": False,
            "text": "1\t张三走进房间。",
        }

    def stats(self, pattern: str) -> dict[str, Any]:
        return {
            "pattern": pattern,
            "total": 1,
            "by_chapter": [{"chapter": 1, "title": "开端", "hits": 1}],
        }


class StubUsage:
    def __init__(self) -> None:
        self.web_calls = 0


def test_booktools_dispatches_through_the_registry() -> None:
    tools = BookTools(StubBook(), None, StubUsage())
    assert tools.execute("search_text", {}) == {"error": "pattern 不能为空"}
    assert tools.execute("stats", {}) == {"error": "pattern 不能为空"}
    assert tools.execute("wiki_search", {"query": "x"})["available"] is False
    assert tools.execute("ghost", {}) == {"error": "未知工具：ghost"}
    listed = tools.execute("list_chapters", {})
    assert listed["total_chapters"] == 1
    found = tools.execute("search_text", {"pattern": "张三"})
    assert found["hits"][0]["text"] == "张三走进房间。"

    original = tools.tool_registry._own["stats"]
    sentinel = {"pattern": "sentinel", "total": 0, "by_chapter": []}
    tools.tool_registry._own["stats"] = dataclasses.replace(
        original, execute=lambda _args, _ctx: sentinel
    )
    assert tools.execute("stats", {"pattern": "x"}) == sentinel


def test_booktools_dispatches_every_tool_through_the_registry(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "on")
    tools = BookTools(StubBook(), None, StubUsage())
    names = [spec.name for spec in NOVEL_TOOL_SPECS]
    for name in names:
        original = tools.tool_registry._own[name]
        tools.tool_registry._own[name] = dataclasses.replace(
            original,
            execute=lambda _args, _ctx, _name=name: {"sentinel": _name},
        )
    for name in names:
        assert tools.execute(name, {}) == {"sentinel": name}


class StubWeb:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def search(self, query: str) -> dict[str, Any]:
        self.queries.append(query)
        return {"query": query, "brief": "brief", "sources": [], "web_usage": {}}


def test_booktools_capability_branches_and_web_search(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "on")
    tools = BookTools(StubBook(), None, StubUsage())
    assert tools.execute("ask_user", {"question": "q"}) == {
        "ask": {"question": "q", "options": []}
    }
    assert tools.execute("research", {"question": "q"})["available"] is False
    assert (
        tools.execute("update_reading_profile", {"kind": "preference", "note": "n"})[
            "updated"
        ]
        is False
    )
    assert tools.execute("book_memory", {"kind": "scenes"})["available"] is False
    assert tools.execute("wiki_get", {"id": "w"})["available"] is False

    web = StubWeb()
    usage = StubUsage()
    wired = BookTools(StubBook(), web, usage)
    found = wired.execute("web_search", {"query": "clocks"})
    assert found["query"] == "clocks"
    assert usage.web_calls == 1
    assert web.queries == ["clocks"]

    calls: list[tuple[str, str, str]] = []

    def update(kind: str, note: str, action: str) -> dict[str, Any]:
        calls.append((kind, note, action))
        return {"updated": True}

    profiled = BookTools(StubBook(), None, StubUsage(), profile_update=update)
    assert profiled.execute(
        "update_reading_profile", {"kind": "preference", "note": "  short  "}
    ) == {"updated": True}
    assert calls == [("preference", "short", "add")]

    researched = BookTools(
        StubBook(),
        None,
        StubUsage(),
        research_runner=lambda question, focus: {
            "brief": question,
            "focus": focus,
        },
    )
    assert researched.execute(
        "research", {"question": "q", "focus": "f"}
    ) == {"brief": "q", "focus": "f"}


def test_booktools_reports_argument_and_runtime_failures_like_before() -> None:
    class BrokenBook(StubBook):
        def describe(self, *, start: int = 1, limit: int = 80) -> dict[str, Any]:
            raise RuntimeError("boom")

    tools = BookTools(BrokenBook(), None, StubUsage())
    assert tools.execute("list_chapters", {}) == {"error": "RuntimeError: boom"}
    missing_chapter = tools.execute("read_chapter", {})
    assert missing_chapter["error"].startswith("参数错误：")


def resolve_relative_import(
    package: list[str], node: ast.ImportFrom
) -> str | None:
    if node.level > len(package):
        return None
    base = package[: len(package) - node.level + 1]
    if node.module:
        base = [*base, *node.module.split(".")]
    return ".".join(base)


def is_core_module(name: str) -> bool:
    return name == "bookfriend.harness" or name.startswith("bookfriend.harness.")


def test_core_harness_does_not_import_domain_types() -> None:
    src = Path(__file__).resolve().parents[1] / "src"
    root = src / "bookfriend" / "harness"
    probe = ast.parse("from ...tools import BOOK_TOOL_SCHEMAS").body[0]
    assert isinstance(probe, ast.ImportFrom)
    assert (
        resolve_relative_import(["bookfriend", "harness", "tools"], probe)
        == "bookfriend.tools"
    )
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        package = list(path.relative_to(src).with_suffix("").parts[:-1])
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] == "novel_harness":
                        violations.append(f"{path}: import {alias.name}")
                    if alias.name == "bookfriend" or (
                        alias.name.startswith("bookfriend.")
                        and not is_core_module(alias.name)
                    ):
                        violations.append(f"{path}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0:
                    module = node.module or ""
                    if module == "novel_harness" or module.startswith(
                        "novel_harness."
                    ):
                        violations.append(f"{path}: from {module}")
                    elif module == "bookfriend" or (
                        module.startswith("bookfriend.")
                        and not is_core_module(module)
                    ):
                        violations.append(f"{path}: from {module}")
                else:
                    target = resolve_relative_import(package, node)
                    if target is None:
                        violations.append(
                            f"{path}: relative import level {node.level} escapes src"
                        )
                    elif not is_core_module(target):
                        violations.append(
                            f"{path}: relative import resolves to {target}"
                        )
    assert violations == []
