from __future__ import annotations

import json
from pathlib import Path

import pytest

from bookfriend.novel.service import NovelLibrary
from bookfriend.novel_app.acceptance import prepare_acceptance_book, resolve_question


def test_resolve_question_prefers_explicit_then_case_id(tmp_path: Path) -> None:
    cases = tmp_path / "cases.jsonl"
    cases.write_text(
        "\n".join(
            [
                json.dumps({"id": "SD-01", "question": "问题一"}),
                json.dumps({"id": "SD-02", "question": "问题二"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    assert resolve_question("  直接提问  ", str(cases), "SD-02") == "直接提问"
    assert resolve_question(None, str(cases), "SD-02") == "问题二"
    with pytest.raises(ValueError, match="not found"):
        resolve_question(None, str(cases), "missing")
    with pytest.raises(ValueError, match="provide --question"):
        resolve_question(None, None, "SD-01")


def test_prepare_acceptance_book_copies_library_into_temp_data(tmp_path: Path) -> None:
    source = tmp_path / "source"
    book = NovelLibrary(source).import_upload(
        "第一章 初遇\n正文\n第二章 重逢\n结束正文\n".encode("utf-8"),
        "sample.txt",
        title="样本",
    )["book"]
    target = tmp_path / "target"
    meta = prepare_acceptance_book(source, book["id"], target)
    assert meta["id"] == book["id"] and meta["title"] == "样本"
    assert (target / "novel" / "library" / book["id"] / "book.json").is_file()
    assert not (target / "sessions").exists()
    with pytest.raises(ValueError, match="book not found"):
        prepare_acceptance_book(source, "missing-book", target)
