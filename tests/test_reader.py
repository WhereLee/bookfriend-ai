from __future__ import annotations

import json
import logging
from pathlib import Path

from bookfriend.reader import DEFAULT_READER_ID, load_reader, reader_path


def test_corrupt_reader_profile_is_preserved_before_rebuild(
    tmp_path: Path, caplog
) -> None:
    book_root = tmp_path / "book-1"
    path = reader_path(book_root)
    path.parent.mkdir(parents=True)
    path.write_text("{ broken", encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        reader = load_reader(book_root, "book-1")

    assert reader.reader_id == DEFAULT_READER_ID
    backups = sorted(path.parent.glob(f"{path.name}.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{ broken"
    rebuilt = json.loads(path.read_text(encoding="utf-8"))
    assert rebuilt["reader_id"] == DEFAULT_READER_ID
    assert any(
        "preserved as" in record.getMessage()
        for record in caplog.records
    )
