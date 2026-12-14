from __future__ import annotations

from bookfriend.prompts import build_research_prompt, build_system_prompt


def test_title_containing_profile_placeholder_is_not_substituted() -> None:
    prompt = build_system_prompt(
        "怪书 {profile} 与 {title}",
        profile_summary="喜欢慢读",
    )
    assert "《怪书 {profile} 与 {title}》" in prompt
    assert "喜欢慢读" in prompt
    assert "{profile}" in prompt
    assert "喜欢慢读 与 {title}" not in prompt


def test_research_title_containing_placeholder_stays_literal() -> None:
    prompt = build_research_prompt("研究 {title}")
    assert "《研究 {title}》" in prompt
