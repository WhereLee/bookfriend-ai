from __future__ import annotations

from typing import Any

from bookfriend.knowledge import ProbeCase
from bookfriend.probe_judge import ProbeJudge
from bookfriend.harness.llm.compat import LLMResponse


class FakeJudgeClient:
    def __init__(self, content: str = "", *, raises: Exception | None = None):
        self.content = content
        self.raises = raises
        self.calls: list[list[dict[str, Any]]] = []

    def chat(
        self,
        messages: list[dict[str, Any]],
        **kwargs: Any,
    ) -> LLMResponse:
        self.calls.append(messages)
        if self.raises is not None:
            raise self.raises
        return LLMResponse(
            content=self.content,
            tool_calls=[],
            annotations=[],
            prompt_tokens=11,
            completion_tokens=3,
            finish_reason="stop",
            cached_tokens=2,
        )


def make_probe(expect: dict[str, Any] | None = None) -> ProbeCase:
    return ProbeCase(
        id="probe-1",
        book_id="book-1",
        question="他为什么留在铁枪庙？",
        expect=expect or {},
    )


def test_judge_without_rubric_passes_without_calling_the_model() -> None:
    client = FakeJudgeClient('{"passed": false, "reason": "不该被用到"}')
    judge = ProbeJudge(client)

    assert judge.judge(make_probe(), "随便什么回答") == (True, "", {})
    assert judge.judge(make_probe({"must_include": ["铁枪庙"]}), "回答") == (
        True,
        "",
        {},
    )
    assert client.calls == []


def test_judge_reads_passed_and_reason_from_json() -> None:
    client = FakeJudgeClient('{"passed": true, "reason": "回答有原文依据"}')
    passed, reason, usage = ProbeJudge(client).judge(
        make_probe({"judge": "必须引用原文"}),
        "他在铁枪庙里中毒。",
    )

    assert passed is True
    assert "回答有原文依据" in reason
    assert usage["llm_calls"] == 1
    assert usage["prompt_tokens"] == 11
    assert usage["completion_tokens"] == 3
    assert usage["cached_tokens"] == 2
    assert len(client.calls) == 1


def test_judge_reports_failure_from_json() -> None:
    client = FakeJudgeClient('{"passed": false, "reason": "回避了问题"}')
    passed, reason, usage = ProbeJudge(client).judge(
        make_probe({"judge": "必须给出结论"}),
        "这个嘛……",
    )

    assert passed is False
    assert "回避了问题" in reason
    assert usage["llm_calls"] == 1


def test_judge_treats_string_false_as_false() -> None:
    client = FakeJudgeClient('{"passed": "false", "reason": "不合格"}')
    passed, _, _ = ProbeJudge(client).judge(
        make_probe({"judge": "必须给出结论"}),
        "回答",
    )

    assert passed is False


def test_judge_accepts_fenced_json() -> None:
    client = FakeJudgeClient('```json\n{"passed": true, "reason": "ok"}\n```')
    passed, reason, _ = ProbeJudge(client).judge(
        make_probe({"judge": "标准"}),
        "回答",
    )

    assert passed is True
    assert reason == "ok"


def test_judge_fails_when_output_is_not_json() -> None:
    client = FakeJudgeClient("我觉得这个回答还行吧")
    passed, reason, usage = ProbeJudge(client).judge(
        make_probe({"judge": "必须给出结论"}),
        "回答",
    )

    assert passed is False
    assert reason
    assert usage["llm_calls"] == 1


def test_judge_fails_when_the_model_call_explodes() -> None:
    client = FakeJudgeClient(raises=RuntimeError("连接断了"))
    passed, reason, usage = ProbeJudge(client).judge(
        make_probe({"judge": "必须给出结论"}),
        "回答",
    )

    assert passed is False
    assert reason
    assert usage["llm_calls"] == 1


def test_judge_treats_non_dict_expect_as_no_rubric() -> None:
    client = FakeJudgeClient('{"passed": false, "reason": "不该被用到"}')
    probe = make_probe()
    probe.expect = "不是字典"

    assert ProbeJudge(client).judge(probe, "回答") == (True, "", {})
    assert client.calls == []


def test_judge_sends_question_rubric_and_answer_to_the_model() -> None:
    client = FakeJudgeClient('{"passed": true, "reason": ""}')
    ProbeJudge(client).judge(make_probe({"judge": "必须引用原文"}), "回答正文")

    system_message = client.calls[0][0]
    user_message = client.calls[0][-1]["content"]
    assert system_message["role"] == "system"
    assert "他为什么留在铁枪庙？" in user_message
    assert "必须引用原文" in user_message
    assert "回答正文" in user_message
