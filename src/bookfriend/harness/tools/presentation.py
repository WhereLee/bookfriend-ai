
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from ..llm.types import TextBlock

ToolCallKind = Literal[
    "read",
    "edit",
    "delete",
    "move",
    "search",
    "execute",
    "fetch",
    "other",
]


@dataclass(frozen=True)
class FileLocation:
    path: str
    line: int | None = None


@dataclass(frozen=True)
class FileDiff:
    path: str
    old_text: str | None
    new_text: str


@dataclass(frozen=True)
class GenericCallView:
    title: str
    kind: ToolCallKind = "other"
    raw_input: Any | None = None
    content: tuple[TextBlock, ...] = ()
    locations: tuple[FileLocation, ...] = ()
    card: Literal["generic"] = "generic"

    def __post_init__(self) -> None:
        object.__setattr__(self, "content", tuple(self.content))
        object.__setattr__(self, "locations", tuple(self.locations))


@dataclass(frozen=True)
class TerminalCallView:
    title: str
    description: str | None = None
    cwd: str | None = None
    card: Literal["terminal"] = "terminal"


@dataclass(frozen=True)
class DiffCallView:
    title: str
    diffs: tuple[FileDiff, ...]
    locations: tuple[FileLocation, ...] = ()
    card: Literal["diff"] = "diff"

    def __post_init__(self) -> None:
        object.__setattr__(self, "diffs", tuple(self.diffs))
        object.__setattr__(self, "locations", tuple(self.locations))


ToolCallView = GenericCallView | TerminalCallView | DiffCallView


@dataclass(frozen=True)
class GenericResultView:
    title: str | None = None
    content: tuple[TextBlock, ...] = ()
    card: Literal["generic"] = "generic"

    def __post_init__(self) -> None:
        object.__setattr__(self, "content", tuple(self.content))


@dataclass(frozen=True)
class TerminalResultView:
    title: str | None = None
    output: str | None = None
    exit_code: int | None = None
    signal: str | None = None
    card: Literal["terminal"] = "terminal"


@dataclass(frozen=True)
class DiffResultView:
    title: str | None = None
    diffs: tuple[FileDiff, ...] = ()
    card: Literal["diff"] = "diff"

    def __post_init__(self) -> None:
        object.__setattr__(self, "diffs", tuple(self.diffs))


@dataclass(frozen=True)
class SearchLineMatch:
    line_number: int
    line: str


@dataclass(frozen=True)
class SearchFileMatches:
    path: str
    matches: tuple[SearchLineMatch, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "matches", tuple(self.matches))


@dataclass(frozen=True)
class SearchMatchesResultView:
    title: str | None = None
    matches: tuple[SearchFileMatches, ...] = ()
    shape: Literal["matches"] = "matches"
    card: Literal["search"] = "search"

    def __post_init__(self) -> None:
        object.__setattr__(self, "matches", tuple(self.matches))


@dataclass(frozen=True)
class SearchPathsResultView:
    title: str | None = None
    paths: tuple[str, ...] = ()
    shape: Literal["paths"] = "paths"
    card: Literal["search"] = "search"

    def __post_init__(self) -> None:
        object.__setattr__(self, "paths", tuple(self.paths))


SearchResultView = SearchMatchesResultView | SearchPathsResultView


@dataclass(frozen=True)
class ReadFileLine:
    number: int
    text: str


@dataclass(frozen=True)
class ReadResultView:
    title: str | None = None
    path: str | None = None
    lines: tuple[ReadFileLine, ...] = ()
    card: Literal["read"] = "read"

    def __post_init__(self) -> None:
        object.__setattr__(self, "lines", tuple(self.lines))


@dataclass(frozen=True)
class WebResultView:
    title: str | None = None
    url: str | None = None
    card: Literal["web"] = "web"


ToolResultView = (
    GenericResultView
    | TerminalResultView
    | DiffResultView
    | SearchResultView
    | ReadResultView
    | WebResultView
)


__all__ = [
    "DiffCallView",
    "DiffResultView",
    "FileDiff",
    "FileLocation",
    "GenericCallView",
    "GenericResultView",
    "ReadFileLine",
    "ReadResultView",
    "SearchFileMatches",
    "SearchLineMatch",
    "SearchMatchesResultView",
    "SearchPathsResultView",
    "SearchResultView",
    "TerminalCallView",
    "TerminalResultView",
    "ToolCallKind",
    "ToolCallView",
    "ToolResultView",
    "WebResultView",
]
