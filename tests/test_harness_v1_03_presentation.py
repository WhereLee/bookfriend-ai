from __future__ import annotations

from bookfriend.harness.llm import TextBlock
from bookfriend.harness.tools import (
    DiffCallView,
    DiffResultView,
    FileDiff,
    GenericCallView,
    GenericResultView,
    ReadFileLine,
    ReadResultView,
    SearchFileMatches,
    SearchLineMatch,
    SearchMatchesResultView,
    SearchPathsResultView,
    TerminalCallView,
    TerminalResultView,
    WebResultView,
)


def test_card_vocabulary_is_tagged_and_immutable() -> None:
    call_views = (
        GenericCallView("search", kind="search"),
        TerminalCallView("ls", cwd="/tmp"),
        DiffCallView("write", (FileDiff("a.txt", None, "x"),)),
    )
    assert [view.card for view in call_views] == ["generic", "terminal", "diff"]

    result_views = (
        GenericResultView("done", (TextBlock("ok"),)),
        TerminalResultView(output="ok", exit_code=0),
        DiffResultView((FileDiff("a.txt", "x", "y"),)),
        SearchMatchesResultView(
            matches=(SearchFileMatches("a.txt", (SearchLineMatch(1, "x"),)),)
        ),
        SearchPathsResultView(paths=("a.txt",)),
        ReadResultView(path="a.txt", lines=(ReadFileLine(1, "x"),)),
        WebResultView(url="https://example.test"),
    )
    assert [view.card for view in result_views] == [
        "generic",
        "terminal",
        "diff",
        "search",
        "search",
        "read",
        "web",
    ]


def test_views_freeze_their_sequence_fields() -> None:
    view = GenericCallView("x", content=(TextBlock("a"),))
    assert isinstance(view.content, tuple)
    assert isinstance(view.locations, tuple)
