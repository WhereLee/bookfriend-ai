from __future__ import annotations

import json
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

from .journal import JournalStore
from .knowledge import KnowledgeStore

_LOCKS: dict[str, threading.RLock] = {}
_REGISTRY_LOCK = threading.Lock()


def _lock_for(path: Path) -> threading.RLock:
    key = os.path.normcase(str(path.resolve()))
    with _REGISTRY_LOCK:
        return _LOCKS.setdefault(key, threading.RLock())


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _load_json(value: Any, default: Any) -> Any:
    try:
        return json.loads(value) if value else default
    except (TypeError, json.JSONDecodeError):
        return default


class KnowledgeDB:

    def __init__(self, knowledge_root: Path):
        self.knowledge_root = Path(knowledge_root)
        self.path = self.knowledge_root / "knowledge.db"
        self.knowledge = KnowledgeStore(self.knowledge_root)
        self.journal = JournalStore(self.knowledge_root / "journal.jsonl")
        self._lock = _lock_for(self.path)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        self._ensure_schema(conn)
        return conn

    @staticmethod
    def _ensure_schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS journal (
                id TEXT PRIMARY KEY,
                book_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                turn INTEGER NOT NULL,
                status TEXT NOT NULL,
                question TEXT NOT NULL,
                answer_excerpt TEXT NOT NULL,
                citations_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_journal_book
                ON journal(book_id);
            CREATE TABLE IF NOT EXISTS wiki_current (
                id TEXT PRIMARY KEY,
                book_id TEXT NOT NULL,
                page TEXT NOT NULL,
                claim TEXT NOT NULL,
                status TEXT NOT NULL,
                confidence TEXT NOT NULL,
                version INTEGER NOT NULL,
                sources_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_wiki_book_status
                ON wiki_current(book_id, status);
            CREATE TABLE IF NOT EXISTS priors_current (
                id TEXT PRIMARY KEY,
                book_id TEXT NOT NULL,
                content TEXT NOT NULL,
                status TEXT NOT NULL,
                confidence TEXT NOT NULL,
                version INTEGER NOT NULL,
                evidence_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_priors_book_status
                ON priors_current(book_id, status);
            CREATE TABLE IF NOT EXISTS probes_current (
                id TEXT PRIMARY KEY,
                book_id TEXT NOT NULL,
                question TEXT NOT NULL,
                kind TEXT NOT NULL,
                expect_json TEXT NOT NULL,
                holdout INTEGER NOT NULL,
                status TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_probes_book_status
                ON probes_current(book_id, status);
            CREATE VIRTUAL TABLE IF NOT EXISTS wiki_fts USING fts5(
                id UNINDEXED,
                book_id UNINDEXED,
                page,
                claim,
                sources_text,
                tokenize='trigram'
            );
            """
        )
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'wiki_fts'"
        ).fetchone()
        if row is not None and "trigram" not in str(row["sql"]).lower():
            conn.executescript(
                """
                DROP TABLE wiki_fts;
                CREATE VIRTUAL TABLE wiki_fts USING fts5(
                    id UNINDEXED,
                    book_id UNINDEXED,
                    page,
                    claim,
                    sources_text,
                    tokenize='trigram'
                );
                DELETE FROM meta WHERE key = 'input_mtimes';
                """
            )

    def _mtimes(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for name in ("journal.jsonl", "wiki.jsonl", "priors.jsonl", "probes.jsonl"):
            path = self.knowledge_root / name
            try:
                out[name] = path.stat().st_mtime_ns
            except OSError:
                out[name] = 0
        return out

    def _stored_mtimes(self, conn: sqlite3.Connection) -> dict[str, int] | None:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = 'input_mtimes'"
        ).fetchone()
        if row is None:
            return None
        data = _load_json(row["value"], None)
        return data if isinstance(data, dict) else None

    def sync(self) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                with conn:
                    current = self._mtimes()
                    if self._stored_mtimes(conn) == current:
                        return False
                    self._rebuild_locked(conn, current)
                    return True
            finally:
                conn.close()

    def rebuild(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                with conn:
                    self._rebuild_locked(conn, self._mtimes())
            finally:
                conn.close()

    def _rebuild_locked(
        self,
        conn: sqlite3.Connection,
        mtimes: dict[str, int],
    ) -> None:
        conn.executescript(
            """
            DELETE FROM journal;
            DELETE FROM wiki_current;
            DELETE FROM priors_current;
            DELETE FROM probes_current;
            DELETE FROM wiki_fts;
            """
        )
        for entry in self.journal.entries():
            conn.execute(
                """
                INSERT OR REPLACE INTO journal
                (id, book_id, session_id, turn, status, question,
                 answer_excerpt, citations_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.id,
                    entry.book_id,
                    entry.session_id,
                    entry.turn,
                    entry.status,
                    entry.question,
                    entry.answer_excerpt,
                    _json(entry.citations),
                    entry.created_at,
                ),
            )
        for entry in self.knowledge.wiki.entries():
            conn.execute(
                """
                INSERT OR REPLACE INTO wiki_current
                (id, book_id, page, claim, status, confidence, version,
                 sources_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.id,
                    entry.book_id,
                    entry.page,
                    entry.claim,
                    entry.status,
                    entry.confidence,
                    entry.version,
                    _json(entry.sources),
                    entry.updated_at,
                ),
            )
            sources_text = " ".join(
                str(source.get("quote", ""))
                for source in entry.sources
            )
            conn.execute(
                """
                INSERT INTO wiki_fts
                (id, book_id, page, claim, sources_text)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    entry.id,
                    entry.book_id,
                    entry.page,
                    entry.claim,
                    sources_text,
                ),
            )
        for prior in self.knowledge.priors.entries():
            conn.execute(
                """
                INSERT OR REPLACE INTO priors_current
                (id, book_id, content, status, confidence, version,
                 evidence_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    prior.id,
                    prior.book_id,
                    prior.content,
                    prior.status,
                    prior.confidence,
                    prior.version,
                    _json(prior.evidence_ids),
                    prior.updated_at,
                ),
            )
        for probe in self.knowledge.probes.entries():
            conn.execute(
                """
                INSERT OR REPLACE INTO probes_current
                (id, book_id, question, kind, expect_json, holdout,
                 status, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    probe.id,
                    probe.book_id,
                    probe.question,
                    probe.kind,
                    _json(probe.expect),
                    1 if probe.holdout else 0,
                    probe.status,
                    probe.updated_at,
                ),
            )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('input_mtimes', ?)",
            (_json(mtimes),),
        )

    def overview(self, book_id: str) -> dict[str, Any]:
        self.sync()
        conn = self._connect()
        try:
            wiki = self._counts(conn, "wiki_current", book_id)
            priors = self._counts(conn, "priors_current", book_id)
            probes = self._counts(conn, "probes_current", book_id)
            journal_count = conn.execute(
                "SELECT COUNT(*) AS n FROM journal WHERE book_id = ?",
                (book_id,),
            ).fetchone()["n"]
            active = conn.execute(
                """
                SELECT id, content, confidence, updated_at
                FROM priors_current
                WHERE book_id = ? AND status = 'active'
                ORDER BY updated_at DESC, id DESC LIMIT 1
                """,
                (book_id,),
            ).fetchone()
            return {
                "book_id": book_id,
                "wiki": wiki,
                "priors": priors,
                "probes": probes,
                "journal": int(journal_count or 0),
                "active_prior": dict(active) if active else None,
            }
        finally:
            conn.close()

    @staticmethod
    def _counts(
        conn: sqlite3.Connection,
        table: str,
        book_id: str,
    ) -> dict[str, int]:
        rows = conn.execute(
            f"SELECT status, COUNT(*) AS n FROM {table} "
            "WHERE book_id = ? GROUP BY status",
            (book_id,),
        ).fetchall()
        return {str(row["status"]): int(row["n"]) for row in rows}

    def list_wiki(
        self,
        book_id: str,
        *,
        status: str | None = None,
        page: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        self.sync()
        conn = self._connect()
        try:
            clauses = ["book_id = ?"]
            params: list[Any] = [book_id]
            if status:
                clauses.append("status = ?")
                params.append(status)
            if page:
                clauses.append("page = ?")
                params.append(page)
            params.append(max(1, min(500, int(limit))))
            rows = conn.execute(
                "SELECT * FROM wiki_current WHERE "
                + " AND ".join(clauses)
                + " ORDER BY updated_at DESC, id DESC LIMIT ?",
                params,
            ).fetchall()
            return [self._wiki_row(row) for row in rows]
        finally:
            conn.close()

    def search_wiki(
        self,
        book_id: str,
        query: str,
        *,
        status: str = "active",
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        text = " ".join(str(query or "").split())
        if not text:
            return self.list_wiki(book_id, status=status, limit=limit)
        self.sync()
        conn = self._connect()
        try:
            terms = [term for term in text.split(" ") if term]
            rows: list[sqlite3.Row] = []
            if len(text) >= 3 and " " not in text:
                clauses = ["w.book_id = ?"]
                params: list[Any] = [book_id]
                if status:
                    clauses.append("w.status = ?")
                    params.append(status)
                match = '"' + text.replace('"', '""') + '"'
                params.extend([match, max(1, min(100, int(limit)))])
                try:
                    rows = conn.execute(
                        """
                        SELECT w.* FROM wiki_current w
                        JOIN wiki_fts f ON f.id = w.id
                        WHERE """
                        + " AND ".join(clauses)
                        + """
                        AND wiki_fts MATCH ?
                        ORDER BY rank
                        LIMIT ?
                        """,
                        params,
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
            if not rows:
                clauses = ["book_id = ?"]
                params = [book_id]
                if status:
                    clauses.append("status = ?")
                    params.append(status)
                term_clauses: list[str] = []
                for term in terms:
                    like = f"%{term}%"
                    term_clauses.append(
                        "(page LIKE ? OR claim LIKE ? OR sources_json LIKE ?)"
                    )
                    params.extend([like, like, like])
                if term_clauses:
                    clauses.append("(" + " AND ".join(term_clauses) + ")")
                params.append(max(1, min(100, int(limit))))
                rows = conn.execute(
                    "SELECT * FROM wiki_current WHERE "
                    + " AND ".join(clauses)
                    + " ORDER BY updated_at DESC, id DESC LIMIT ?",
                    params,
                ).fetchall()
            return [self._wiki_row(row) for row in rows]
        finally:
            conn.close()

    @staticmethod
    def _wiki_row(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["sources"] = _load_json(data.pop("sources_json", ""), [])
        return data

    def list_priors(
        self,
        book_id: str,
        *,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        self.sync()
        conn = self._connect()
        try:
            clauses = ["book_id = ?"]
            params: list[Any] = [book_id]
            if status:
                clauses.append("status = ?")
                params.append(status)
            params.append(max(1, min(500, int(limit))))
            rows = conn.execute(
                "SELECT * FROM priors_current WHERE "
                + " AND ".join(clauses)
                + " ORDER BY updated_at DESC, id DESC LIMIT ?",
                params,
            ).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                data = dict(row)
                data["evidence_ids"] = _load_json(
                    data.pop("evidence_json", ""),
                    [],
                )
                out.append(data)
            return out
        finally:
            conn.close()

    def list_probes(
        self,
        book_id: str,
        *,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        self.sync()
        conn = self._connect()
        try:
            clauses = ["book_id = ?"]
            params: list[Any] = [book_id]
            if status:
                clauses.append("status = ?")
                params.append(status)
            params.append(max(1, min(500, int(limit))))
            rows = conn.execute(
                "SELECT * FROM probes_current WHERE "
                + " AND ".join(clauses)
                + " ORDER BY updated_at DESC, id DESC LIMIT ?",
                params,
            ).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                data = dict(row)
                data["expect"] = _load_json(data.pop("expect_json", ""), {})
                data["holdout"] = bool(data.get("holdout"))
                out.append(data)
            return out
        finally:
            conn.close()
