from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from novel_harness.config import PROJECT_ROOT


@dataclass(frozen=True, slots=True)
class Settings:
    library_root: Path
    claim_check: bool
    internal_auth_secret: str
    max_upload_bytes: int
    book_cache_size: int


def load_settings() -> Settings:
    library_root = Path(
        os.environ.get(
            "BOOKFRIEND_LIBRARY_ROOT",
            str(PROJECT_ROOT / "data" / "library"),
        )
    ).expanduser()
    claim_check = os.environ.get("BOOKFRIEND_CLAIM_CHECK", "off").strip().lower() in (
        "1",
        "on",
        "true",
        "yes",
    )
    internal_auth_secret = os.environ.get(
        "BOOKFRIEND_INTERNAL_AUTH_SECRET", ""
    ).strip()
    book_cache_size = max(
        1,
        int(os.environ.get("BOOKFRIEND_BOOK_CACHE_SIZE", "8")),
    )
    return Settings(
        library_root=library_root,
        claim_check=claim_check,
        internal_auth_secret=internal_auth_secret,
        max_upload_bytes=80 * 1024 * 1024,
        book_cache_size=book_cache_size,
    )
