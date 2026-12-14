from __future__ import annotations

from bookfriend.state import CHAT_TODOS, DEFAULT_GOAL, chat_state


def build(**overrides: object) -> dict:
    kwargs = {
        "topic": "主角的选择",
        "turn": 1,
        "user_text": "我觉得他不该去。",
        "last_answer": "上一轮我说他去了。",
        "last_tools": ["search_text", "read_chapter"],
        "goal": "",
        "book_title": "",
    }
    kwargs.update(overrides)
    return chat_state(**kwargs)


def test_first_turn_and_follow_up_turn_use_different_rules() -> None:
    first = build(turn=1)["turn_rule"]
    follow_up = build(turn=2)["turn_rule"]

    assert first != follow_up
    assert "第一轮" in first
    assert "追问" in follow_up


def test_every_turn_after_the_first_uses_the_follow_up_rule() -> None:
    assert build(turn=2)["turn_rule"] == build(turn=7)["turn_rule"]


def test_goal_falls_back_to_the_book_title_when_empty() -> None:
    state = build(goal="", book_title="测试小说")

    assert "测试小说" in state["goal"]
    assert state["goal"] != DEFAULT_GOAL


def test_goal_falls_back_to_the_generic_default_without_a_book_title() -> None:
    assert build(goal="", book_title="")["goal"] == DEFAULT_GOAL


def test_explicit_goal_is_kept_even_with_a_book_title() -> None:
    state = build(goal="只聊叙事手法", book_title="测试小说")

    assert state["goal"] == "只聊叙事手法"
    assert "测试小说" not in state["goal"]


def test_state_carries_the_conversation_ledger_fields() -> None:
    state = build(
        topic="主角的选择",
        turn=3,
        user_text="我不同意。",
        last_answer="他最后还是去了。",
        last_tools=["read_chapter"],
        goal="聊透动机",
    )

    assert state["topic"] == "主角的选择"
    assert state["turn"] == 3
    assert state["user_position"] == "我不同意。"
    assert state["ai_last_stance"] == "他最后还是去了。"
    assert state["last_tools"] == ["read_chapter"]
    assert state["todos"] == CHAT_TODOS
    assert state["note"]


def test_todos_are_copied_per_call() -> None:
    first = build()
    first["todos"].append("改坏了")

    assert build()["todos"] == CHAT_TODOS


def test_last_tools_is_copied_so_external_mutation_does_not_leak() -> None:
    tools = ["search_text", "read_chapter"]
    state = build(last_tools=tools)
    tools.append("write_something")
    assert state["last_tools"] == ["search_text", "read_chapter"]
    state["last_tools"].append("mutated")
    assert tools == ["search_text", "read_chapter", "write_something"]
