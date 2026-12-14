from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bookfriend.ingest import ingest_bytes
from bookfriend.library import Library
from bookfriend.profile import (
    BookProfile,
    apply_profile_note,
    build_profile,
    load_profile,
    save_profile,
)
from novel_harness.book import Book
from bookfriend.harness.llm.compat import LLMResponse


class FakeClient:
    def __init__(self, content: str):
        self.content = content
        self.calls = 0

    def chat(self, messages: list[dict[str, Any]], **kwargs: Any) -> LLMResponse:
        self.calls += 1
        return LLMResponse(
            content=self.content,
            tool_calls=[],
            annotations=[],
            prompt_tokens=100,
            completion_tokens=50,
            finish_reason="stop",
        )


def make_book(tmp_path: Path) -> Book:
    library = Library(tmp_path / "library")
    record = ingest_bytes(
        library,
        data=(
            "第一章 开端\n张三走进房间。\n"
            "第二章 转折\n李四离开。\n"
            "第三章 结局\n王五出现。\n"
        ).encode("utf-8"),
        title="测试小说",
    )
    return Book(library.root, record.id, title=record.title)


def test_build_profile_parses_agent_json(tmp_path: Path) -> None:
    client = FakeClient(
        json.dumps(
            {
                "genre": "悬疑",
                "narrative_style": "第一人称",
                "cast": [{"name": "张三", "role": "主角", "aliases": []}],
                "terms": ["书房"],
                "themes": ["记忆"],
                "boundaries": ["不要提前揭凶手"],
                "angles": ["线索"],
                "overlay": "先讨论线索，再谈结论。",
                "confidence": "medium",
            },
            ensure_ascii=False,
        )
    )

    profile = build_profile(
        client,
        make_book(tmp_path),
        title="测试小说",
    )

    assert profile.genre == "悬疑"
    assert profile.cast[0]["name"] == "张三"
    assert profile.confidence == "medium"
    assert profile.boundaries == ["不要提前揭凶手"]
    assert "不要提前揭凶手" not in profile.summary()
    assert "射雕" not in profile.summary()


def test_build_profile_falls_back_on_bad_json(tmp_path: Path) -> None:
    client = FakeClient("not json")

    profile = build_profile(
        client,
        make_book(tmp_path),
        title="测试小说",
    )

    assert profile.title == "测试小说"
    assert profile.confidence == "low"
    assert profile.cast == []


def test_short_book_gets_heuristic_navigation(tmp_path: Path) -> None:
    library = Library(tmp_path / "library")
    record = ingest_bytes(
        library,
        data=(
            "第一章 雨夜\n"
            "林默推开旧书店的门。柜台上有一张纸条。\n"
            "第二章 纸条\n"
            "纸条上只有一句话：不要相信灯塔。\n"
            "第三章 灯塔\n"
            "林默走到海边，灯塔没有亮。\n"
        ).encode("utf-8"),
        title="短书",
    )
    book = Book(library.root, record.id, title=record.title)

    profile = build_profile(
        FakeClient("{}"),
        book,
        title=record.title,
    )

    assert [person["name"] for person in profile.cast] == ["林默"]
    assert "灯塔" in profile.terms
    assert "纸条" in profile.terms
    assert profile.confidence == "low"
    assert profile.boundaries
    assert "林默" in profile.summary()


def test_agent_can_record_durable_profile_notes() -> None:
    profile = BookProfile(
        title="测试小说",
        overlay="",
        boundaries=["不要提前揭凶手"],
        angles=["线索"],
        confidence="medium",
        version=1,
    )

    updated = apply_profile_note(
        profile,
        "preference",
        "用户偏好短回答：先给判断，最多两三段。",
    )
    assert updated is not None
    assert updated.version == 2
    assert "用户偏好短回答" in updated.overlay
    assert updated.boundaries == ["不要提前揭凶手"]

    boundary = apply_profile_note(updated, "boundary", "不要主动提结局。")
    assert boundary is not None
    assert boundary.version == 3
    assert boundary.boundaries[-1] == "不要主动提结局。"

    angle = apply_profile_note(boundary, "angle", "多聊人物动机。")
    assert angle is not None
    assert angle.version == 4
    assert angle.angles[-1] == "多聊人物动机。"

    assert (
        apply_profile_note(
            angle,
            "preference",
            "用户偏好短回答：先给判断，最多两三段。",
        )
        is None
    )
    assert apply_profile_note(angle, "preference", "   ") is None

    removed = apply_profile_note(
        angle,
        "boundary",
        "不要主动提结局。",
        "remove",
    )
    assert removed is not None
    assert "不要主动提结局。" not in removed.boundaries
    assert apply_profile_note(
        removed,
        "boundary",
        "不存在的规则",
        "remove",
    ) is None

    no_pref = apply_profile_note(
        removed,
        "preference",
        "用户偏好短回答",
        "remove",
    )
    assert no_pref is not None
    assert "用户偏好短回答" not in no_pref.overlay


def test_profile_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "profile.json"
    profile = build_profile(
        FakeClient("{}"),
        make_book(tmp_path),
        title="测试小说",
    )
    save_profile(path, profile)

    loaded = load_profile(path)
    assert loaded is not None
    assert loaded.title == "测试小说"
