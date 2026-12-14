
from __future__ import annotations

import time
import uuid
from typing import TYPE_CHECKING, Any

from bookfriend.app.runtime import build_book_system_text
from bookfriend.book_map import BookMap
from bookfriend.domains.novel.pack import build_novel_pack
from bookfriend.domains.web import WebSearcher
from bookfriend.harness.agent import AgentLoop, AgentOptions, new_user_message
from bookfriend.harness.context import SystemPrompt
from bookfriend.harness.domain import DomainPackRegistry
from bookfriend.harness.knowledge import ProbeAnswer, knowledge_tool_filter
from bookfriend.harness.knowledge.probe import fold_events
from bookfriend.harness.session import Session, SessionHeader
from bookfriend.harness.tools import ToolRegistry
from bookfriend.knowledge import KnowledgeStore
from bookfriend.memory import BookMemory
from bookfriend.tools import BookTools
from bookfriend.usage import Usage

if TYPE_CHECKING:
    from bookfriend.app.runtime import ProductionHarness
    from bookfriend.library import BookRecord

_REFUSAL_MARKERS = (
    "high risk",
    "request was rejected",
    "considered high risk",
    "无法提供",
    "不能提供",
    "cannot assist",
    "can't assist",
)


def _is_refusal(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _REFUSAL_MARKERS)


class HarnessProbeRunner:

    def __init__(
        self,
        harness: "ProductionHarness",
        record: "BookRecord",
        prior_text: str = "",
        prior_id: str = "",
    ) -> None:
        self.harness = harness
        self.record = record
        self.prior_text = prior_text
        self.prior_id = prior_id
        self._book: Any | None = None
        self._knowledge = KnowledgeStore(record.knowledge_root)


    def run_question(self, question: str) -> ProbeAnswer:
        started = time.perf_counter()
        session = Session(
            SessionHeader(
                id=f"probe-{uuid.uuid4().hex[:12]}",
                created_at=int(time.time() * 1000),
                cwd=str(self.record.root),
                metadata={
                    "bookId": self.record.id,
                    "title": self.record.title,
                    "corpusFingerprint": self.record.corpus_fingerprint,
                },
            )
        )
        usage = Usage()
        agent = None
        unmount = None
        try:
            agent, unmount = self._build(session, usage)
            agent.followup(new_user_message(question))
            agent.when_idle()
            answer, status, trace, totals = fold_events(session.events)
            if status == "ok" and (
                _is_refusal(answer) or not answer.strip()
            ):
                status = "failed"
            return ProbeAnswer(
                question=question,
                answer=answer,
                status=status,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                usage=_legacy_usage(usage, totals),
                tool_trace=trace,
            )
        except Exception as error:
            answer = ""
            trace: list[dict[str, Any]] = []
            totals: dict[str, int] = {}
            try:
                answer, _status, trace, totals = fold_events(session.events)
            except Exception:
                pass
            return ProbeAnswer(
                question=question,
                answer=answer,
                status="failed",
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                usage=_legacy_usage(usage, totals),
                tool_trace=trace,
                trace=[str(error)],
            )
        finally:
            if agent is not None:
                agent.dispose()
            if unmount is not None:
                unmount()


    def _build(
        self, session: Session, usage: Usage
    ) -> tuple[Any, Any]:
        harness = self.harness
        if harness.provider is None:
            raise RuntimeError("未配置模型 API key")
        if self._book is None:
            self._book = self.record.book(harness.library.root)
        web = WebSearcher(harness.provider, harness.model, usage)
        host = BookTools(
            self._book,
            web,
            usage,
            memory=BookMemory(self.record.memory_root),
            book_map=BookMap(self.record.root, self.record.memory_root),
            knowledge=self._knowledge,
            research_runner=None,
            profile_update=None,
        )
        registry = DomainPackRegistry()
        registry.register(build_novel_pack(host))
        tools = ToolRegistry()
        prompt = SystemPrompt()
        unmount = registry.mount(tools=tools, prompt=prompt)
        section_dispose = prompt.section(
            "knowledge-system",
            build_book_system_text(self.record, prior_text=self.prior_text),
            order=-1000,
            interpolate=False,
        )

        def cleanup() -> None:
            section_dispose()
            unmount()

        route = harness.route_plan.routes[0]
        options = AgentOptions(
            provider=route.provider,
            model=route.model,
            temperature=harness.temperature,
            max_tokens=harness.max_tokens,
            turn_time_budget_s=harness.time_budget_s,
            route_plan=harness.route_plan,
            tool_filter=knowledge_tool_filter(
                tool.name for tool in tools.get_all()
            ),
        )
        loop = AgentLoop(
            llm=harness.llm,
            tool_registry=tools,
            system_prompt=prompt,
        )
        agent = loop.create(session, options).agent
        return agent, cleanup


def build_probe_factory(
    harness: "ProductionHarness", record: "BookRecord"
):

    def factory(prior_text: str, prior_id: str) -> HarnessProbeRunner:
        return HarnessProbeRunner(harness, record, prior_text, prior_id)

    return factory


def _legacy_usage(usage: Usage, totals: dict[str, int]) -> dict[str, int]:

    merged = {key: int(value) for key, value in usage.as_dict().items()}
    for key, value in totals.items():
        merged[key] = merged.get(key, 0) + int(value)
    merged["cache_miss_tokens"] = max(
        0, merged["prompt_tokens"] - merged["cached_tokens"]
    )
    return merged


__all__ = ["HarnessProbeRunner", "build_probe_factory"]
