from __future__ import annotations

import json
from pathlib import Path

from a5_journal_helpers import build_golden

GOLDEN_PATH = Path(__file__).with_name("fixtures") / "a5-journal-golden.json"


def test_session_journal_output_is_bit_for_bit_golden(tmp_path: Path) -> None:
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    actual = build_golden(tmp_path)
    assert actual == golden
