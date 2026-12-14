from __future__ import annotations

from typing import Any

DEFAULT_GOAL = "和用户聊这本书，形成有依据、有立场的判断，不强行说服。"

CHAT_TODOS = [
    "判断这句话在事实层还是价值层",
    "需要时回原文核对",
    "给出判断或追问",
]


def chat_state(
    *,
    topic: str,
    turn: int,
    user_text: str,
    last_answer: str,
    last_tools: list[str],
    goal: str,
    book_title: str = "",
) -> dict[str, Any]:
    return {
        "topic": topic,
        "turn": turn,
        "user_position": user_text,
        "ai_last_stance": last_answer,
        "last_tools": list(last_tools),
        "goal": goal
        or (
            f"和用户聊《{book_title}》，形成有依据、有立场的判断，不强行说服。"
            if book_title
            else DEFAULT_GOAL
        ),
        "todos": list(CHAT_TODOS),
        "turn_rule": (
            "第一轮：一个判断 + 一个具体场景 + 一个自然的接口；"
            "长度由问题决定，需要查就查。"
            if turn == 1
            else "追问：先接住用户的新证据，再决定改不改；"
            "一次推进一个点，不重复上一轮。"
        ),
        "note": "保持立场；只在证据或论证真的改变时修改。",
    }
