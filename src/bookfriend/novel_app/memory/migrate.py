from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .config import MemoryConfig

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def _psycopg():
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:  # pragma: no cover - depends on local optional driver
        raise RuntimeError(
            "psycopg is required for the memory PostgreSQL store; install the memory extra"
        ) from exc
    return psycopg, dict_row


def connect(dsn: str, *, autocommit: bool = False):
    psycopg, dict_row = _psycopg()
    return psycopg.connect(dsn, row_factory=dict_row, autocommit=autocommit)


def apply_migrations(dsn: str, *, directory: Path | None = None) -> list[str]:
    base = directory or MIGRATIONS_DIR
    files = sorted(path for path in base.glob("*.sql") if path.is_file())
    applied: list[str] = []
    psycopg, dict_row = _psycopg()
    with psycopg.connect(dsn, row_factory=dict_row, autocommit=False) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS memory_migrations (
                version TEXT PRIMARY KEY,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        conn.commit()
        for path in files:
            version = path.stem
            row = conn.execute(
                "SELECT version FROM memory_migrations WHERE version = %s", (version,)
            ).fetchone()
            if row is not None:
                continue
            sql = path.read_text(encoding="utf-8")
            conn.execute(sql)
            conn.execute(
                "INSERT INTO memory_migrations (version) VALUES (%s)", (version,)
            )
            conn.commit()
            applied.append(version)
    return applied


def schema_status(dsn: str) -> dict[str, Any]:
    try:
        psycopg, dict_row = _psycopg()
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            rows = conn.execute(
                "SELECT key, value FROM memory_meta ORDER BY key"
            ).fetchall()
        return {"ok": True, "meta": {row["key"]: row["value"] for row in rows}}
    except Exception as exc:  # noqa: BLE001 - status reports failure
        return {"ok": False, "error": str(exc)[:300]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply PostgreSQL migrations for the memory system.")
    parser.add_argument("--dsn", default=os.environ.get("HARNESS_MEMORY_PG_DSN", ""))
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--migrations-dir", default=None)
    args = parser.parse_args(argv)
    dsn = str(args.dsn or "").strip()
    if not dsn:
        config = MemoryConfig.from_env()
        dsn = config.pg_dsn
    if not dsn:
        print("memory DSN is not configured", file=sys.stderr)
        return 2
    if args.status:
        print(json.dumps(schema_status(dsn), ensure_ascii=False, indent=2))
        return 0
    directory = Path(args.migrations_dir) if args.migrations_dir else None
    applied = apply_migrations(dsn, directory=directory)
    print(json.dumps({"applied": applied, "schema": schema_status(dsn)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
