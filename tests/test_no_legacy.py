from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"

FORBIDDEN = [
    "射雕",
    "神雕",
    "黄药师",
    "郭靖",
    "周伯通",
    "黄蓉",
    "欧阳锋",
    "杨康",
    "金庸",
]


def test_runtime_modules_have_no_fixed_book_terms() -> None:
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for term in FORBIDDEN:
            assert term not in text, f"{path} still contains {term}"
