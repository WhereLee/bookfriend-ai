"""Pytest configuration and fixtures for real PostgreSQL memory integration tests.

Contract anchors:
- docs/memory-coding-spec.md §13.1 真实 PG 集成层 / §13.2
- docs/memory-development-plan.md §4 M0 第 10 点、P1.1/P1.2
- Environment variable BOOKFRIEND_TEST_PG_DSN

Hard rules (never skip):
- When BOOKFRIEND_TEST_PG_DSN is missing, importing this module raises RuntimeError at
  collection time: running `pytest tests_pg` always means "test against real PG".
- Safety guard: the DSN database name must contain "test" (e.g. bookfriend_memory_test),
  so tests can never touch the production database `bookfriend_memory`.
"""

from __future__ import annotations

import os
import sys
import uuid
from collections import namedtuple
from pathlib import Path
from typing import Any, Callable, Iterator

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

_REPO_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _REPO_SRC not in sys.path:
    sys.path.insert(0, _REPO_SRC)

_DSN_ENV = "BOOKFRIEND_TEST_PG_DSN"
_TEMP_DB_PREFIX = "bf_mem_test_"


def _load_admin_dsn() -> str:
    dsn = os.environ.get(_DSN_ENV, "").strip()
    if not dsn:
        raise RuntimeError(
            f"{_DSN_ENV} is not set: tests_pg requires an explicit test PostgreSQL DSN "
            "(skipping is forbidden; point it at a database whose name contains 'test')."
        )
    params = conninfo_to_dict(dsn)
    dbname = str(params.get("dbname") or "")
    if "test" not in dbname.lower():
        raise RuntimeError(
            f"refusing to run tests_pg: database name {dbname!r} does not contain 'test'; "
            "never point tests_pg at the production database."
        )
    return dsn


ADMIN_DSN = _load_admin_dsn()

TempPgDb = namedtuple("TempPgDb", ["name", "dsn", "settings"])


def _temp_db_dsn(admin_dsn: str, name: str) -> str:
    params = dict(conninfo_to_dict(admin_dsn))
    params["dbname"] = name
    return make_conninfo(**params)


def _create_temp_database(admin_dsn: str, name: str) -> str:
    if len(name) > 63:
        raise RuntimeError(f"temporary database name too long: {name!r}")
    if "test" not in name.lower():
        raise RuntimeError(f"temporary database name must contain 'test': {name!r}")
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    dsn = _temp_db_dsn(admin_dsn, name)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    return dsn


def _drop_temp_database(admin_dsn: str, name: str) -> None:
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (name,),
        )
        try:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        except psycopg.errors.FeatureNotSupported:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}"')


@pytest.fixture(scope="session")
def admin_dsn() -> str:
    """Administrative DSN (database name must contain 'test') read from BOOKFRIEND_TEST_PG_DSN."""
    return ADMIN_DSN


@pytest.fixture
def temp_pg_db(admin_dsn: str) -> Iterator[Callable[[], TempPgDb]]:
    """Factory fixture: each call creates an isolated temporary database and drops it on teardown."""
    created: list[str] = []

    def _factory() -> TempPgDb:
        from bookfriend.novel_app.memory.config import MemorySettings

        name = f"{_TEMP_DB_PREFIX}{uuid.uuid4().hex[:8]}"
        dsn = _create_temp_database(admin_dsn, name)
        created.append(name)
        params = conninfo_to_dict(admin_dsn)
        mapping: dict[str, str] = {
            "BOOKFRIEND_MEMORY_ENABLED": "true",
            "BOOKFRIEND_MEMORY_PG_HOST": str(params.get("host") or "127.0.0.1"),
            "BOOKFRIEND_MEMORY_PG_PORT": str(params.get("port") or "5432"),
            "BOOKFRIEND_MEMORY_PG_DB": name,
            "BOOKFRIEND_MEMORY_PG_USER": str(params.get("user") or "postgres"),
            "BOOKFRIEND_MEMORY_PG_PASSWORD": str(params.get("password") or ""),
            "BOOKFRIEND_MEMORY_TURN_THRESHOLD": "10",
        }
        settings: Any = MemorySettings.from_mapping(mapping)
        return TempPgDb(name=name, dsn=dsn, settings=settings)

    yield _factory

    for name in reversed(created):
        _drop_temp_database(admin_dsn, name)


@pytest.fixture
def temp_db(temp_pg_db: Callable[[], TempPgDb]) -> TempPgDb:
    """Convenience fixture: one isolated temporary database for the current test."""
    return temp_pg_db()
