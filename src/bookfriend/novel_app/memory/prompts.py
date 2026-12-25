from __future__ import annotations

import json
from typing import Any, Mapping

EXTRACTION_SYSTEM_PROMPT = """你是“书友”的记忆抽取器。你的任务是把一轮对话里与读者、书友、双方相处或对话本身有关的内容，整理成可审计的记忆候选。

严格规则：
1. 只记录**对话与关系产生的记忆**；绝不记录小说原文、章节内容、人物设定、世界观或任何“书里的事实”。读者对书里人物/情节的看法可以作为读者的观点记录，但必须标明是读者说过或你的观察，不得写成书内事实。
2. 只依据本轮对话文本；不得编造。每条事实必须给出本轮消息的 event_seq 和短引文（quote 必须是该消息中出现的原文片段）。无法定位的内容不要输出。
3. 不要记录 system、developer、工具输出、系统提醒的内容，也不要记录书友自己的分析当读者事实。source 为 assistant 的证据不能用来证明读者特点。
4. 区分表达性质：reported=读者明确说过；observed=对话中可直接观察到的互动；inferred=你的推断（必须保守）；evaluative=评价。不要给读者做心理诊断或贴敏感标签。
5. 只写有信息量的内容，不要空泛套话；不要使用“总是/从不/每次/一定”等绝对说法。
6. 如果没有值得长期保留的内容，facts 与 prospective 可以为空；不要为了凑数造事实。
7. 只输出一个严格 JSON 对象，不要 Markdown 代码围栏，不要额外解释。字段只能包含 episode、facts、prospective、affect。

JSON 结构：
{
  "episode": {
    "title": "不超过30字的主题",
    "summary": "不超过80字，说明这段对话发生了什么",
    "valence": -1到1之间的数或null,
    "arousal": 0到1之间的数或null,
    "event_time": "ISO时间或null",
    "evidence": [{"event_seq": 12, "quote": "短引文"}]
  } | null,
  "facts": [
    {
      "fact_type": "preference|habit|opinion|reading_state|event|relationship_observation|context",
      "subject": "reader|companion|relationship|conversation",
      "epistemic_type": "reported|observed|inferred|evaluative",
      "content": "一句原子事实",
      "importance": 0到1,
      "confidence": 0到1,
      "valence": -1到1或null,
      "arousal": 0到1或null,
      "evidence": [{"event_seq": 12, "quote": "短引文"}]
    }
  ],
  "prospective": [
    {
      "content": "待续话题/承诺/计划",
      "trigger": "next_session|topic|time|none",
      "due_at": "ISO时间或null",
      "evidence": [{"event_seq": 12, "quote": "短引文"}]
    }
  ],
  "affect": {
    "summary": "读者此刻的情绪/语气语境",
    "valence": -1到1或null,
    "arousal": 0到1或null,
    "evidence": [{"event_seq": 12, "quote": "短引文"}]
  } | null
}
"""

REFLECTION_SYSTEM_PROMPT = """你是“书友”的记忆反思器。输入是一批已经提取的事实与相关旧记忆；请从多条事实中归纳更高层、对后续相处有信息量的规律，而不是复述单次事件。

规则：
- 每条反思必须列出它依据的 fact id（based_on，只能使用输入里给出的 id）；
- 只基于输入事实，不得引入输入之外的书内事实或臆测；
- 概括层级：关系/相处方式/偏好/反复出现的模式；不要把反思写成某一次事件的经过；
- 不使用“总是/从不/每次/一定”等绝对化措辞；信息不足就少写或不写；
- 书友自己说过的话不能作为读者特点或相处规律的依据；
- 如果已有反思已经覆盖，请不要重复生成，宁可返回空数组；
- 最多输出 3 条；只输出严格 JSON：{"reflections":[{"content":"...","based_on":["fact-id"],"importance":0.0,"confidence":0.0}]}
"""

SUMMARY_SYSTEM_PROMPT = """你是“书友”的对话摘要器。输入是一批尚未被摘要覆盖的对话经历（episodes）；请把它们压缩成一段对后续对话有帮助的简短摘要。

规则：
- 只总结输入里的对话/读者/相处内容；不要写入小说原文或书内事实；
- 说明发生过什么、读者关心什么、有哪些待续或情绪线索；不要编造；
- 不写成逐条清单，不使用绝对化措辞；
- 只输出严格 JSON：{"summary":"不超过120字","importance":0.0,"confidence":0.0}
"""

MERGE_SYSTEM_PROMPT = """你是“书友”的记忆合并裁决器。输入是一条新候选记忆，以及同一作用域内与它相似的旧记忆。

请判断新候选与旧记忆的关系，输出严格 JSON：
{"decision":"new|merge|supersede|contradict|ignore","target_id":"旧记忆id或null","merged_content":"merge时的合并正文或null","reason":"简短理由"}

判断规则：
- new：没有合适旧记忆，作为新条目；
- merge：与某条旧记忆是同一件事的补充/改写，保留旧 id，merged_content 给出合并后的完整正文；
- supersede：新候选更准确或更新，取代旧条目；
- contradict：二者冲突且需要保留两条待裁决；
- ignore：重复、噪音或不符合记忆范围，不记录；
- 不要因为语义相似就合并不同的事实；不确定时优先 contradict 或 new。
"""


def build_extraction_user_payload(
    *,
    book_id: str | None,
    session_id: str,
    turn_index: int | None,
    transcript: list[dict[str, Any]],
) -> str:
    payload = {
        "bookId": book_id,
        "sessionId": session_id,
        "turn": turn_index,
        "transcript": transcript,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def build_reflection_user_payload(
    *,
    scope: Mapping[str, Any],
    facts: list[dict[str, Any]],
    existing_reflections: list[dict[str, Any]],
) -> str:
    payload = {
        "scope": dict(scope),
        "facts": facts,
        "existingReflections": existing_reflections,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def build_merge_user_payload(
    *,
    candidate: Mapping[str, Any],
    existing: list[dict[str, Any]],
) -> str:
    payload = {"candidate": dict(candidate), "existing": existing}
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def build_summary_user_payload(
    *,
    scope: Mapping[str, Any],
    episodes: list[dict[str, Any]],
) -> str:
    payload = {"scope": dict(scope), "episodes": episodes}
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


__all__ = [
    "EXTRACTION_SYSTEM_PROMPT",
    "MERGE_SYSTEM_PROMPT",
    "REFLECTION_SYSTEM_PROMPT",
    "SUMMARY_SYSTEM_PROMPT",
    "build_extraction_user_payload",
    "build_merge_user_payload",
    "build_reflection_user_payload",
    "build_summary_user_payload",
]
