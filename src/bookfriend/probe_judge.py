from __future__ import annotations

import json
from typing import Any

from .knowledge import ProbeCase

_SYSTEM_PROMPT = """你是书友知识库的评测员。

请根据问题、回答和评分标准，判断回答是否合格。
不要用外部知识补充；只看回答是否满足评分标准。
如果回答包含明确的事实错误、错误归因或自相矛盾，判 false。
如果回答回避问题、没有给出结论，判 false。
只输出 JSON：
{"passed": true, "reason": ""}
"""


def _parse_json(text: str) -> dict[str, Any]:
    raw = str(text or "").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("judge 没有输出 JSON")
    data = json.loads(raw[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("judge 输出不是对象")
    return data


class ProbeJudge:
    def __init__(self, client: Any, *, max_tokens: int = 1200):
        self.client = client
        self.max_tokens = max(200, int(max_tokens))

    def judge(
        self,
        probe: ProbeCase,
        answer: str,
    ) -> tuple[bool, str, dict[str, int]]:
        rubric = ""
        expect = probe.expect if isinstance(probe.expect, dict) else {}
        rubric = str(expect.get("judge") or "").strip()
        if not rubric:
            return True, "", {}
        messages = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    f"问题：{probe.question}\n\n"
                    f"评分标准：{rubric}\n\n"
                    f"回答：{str(answer or '')[:12000]}\n\n"
                    "请只输出 JSON。"
                ),
            },
        ]
        try:
            response = self.client.chat(
                messages,
                temperature=0.0,
                max_tokens=self.max_tokens,
            )
        except Exception as exc:
            return False, f"judge 调用失败：{type(exc).__name__}: {exc}"[:300], {
                "llm_calls": 1
            }
        usage = {
            "prompt_tokens": int(response.prompt_tokens or 0),
            "completion_tokens": int(response.completion_tokens or 0),
            "cached_tokens": int(response.cached_tokens or 0),
            "llm_calls": 1,
        }
        try:
            data = _parse_json(response.content)
            raw = data.get("passed")
            if isinstance(raw, bool):
                passed = raw
            else:
                passed = str(raw or "").strip().lower() in (
                    "true",
                    "1",
                    "yes",
                )
            reason = str(data.get("reason") or "")[:300]
            return passed, reason, usage
        except (ValueError, json.JSONDecodeError) as exc:
            return False, f"judge 输出无效：{exc}"[:300], usage
