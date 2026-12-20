"""Persistent memory: facts, notes (FTS5), and conversation history (SQLite)."""
from __future__ import annotations

import datetime as _dt
import re
import sqlite3
import threading
from pathlib import Path


class Memory:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._con = sqlite3.connect(str(db_path), check_same_thread=False)
        self._con.execute("PRAGMA journal_mode=WAL")
        self._init_schema()

    def _init_schema(self):
        with self._lock, self._con:
            c = self._con
            c.execute(
                """CREATE TABLE IF NOT EXISTS facts (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            c.execute(
                """CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )"""
            )
            c.execute(
                """CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
                    text, content='notes', content_rowid='id'
                )"""
            )
            c.execute(
                """CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN
                    INSERT INTO notes_fts(rowid, text) VALUES (new.id, new.text);
                END"""
            )
            c.execute(
                """CREATE TRIGGER IF NOT EXISTS notes_ad AFTER DELETE ON notes BEGIN
                    INSERT INTO notes_fts(notes_fts, rowid, text) VALUES('delete', old.id, old.text);
                END"""
            )
            c.execute(
                """CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    ts TEXT NOT NULL
                )"""
            )

    @staticmethod
    def _now() -> str:
        return _dt.datetime.now().isoformat(timespec="seconds")

    # ---------------- facts ----------------
    def remember(self, key: str, value: str):
        key = (key or "").strip()[:80]
        value = (value or "").strip()[:500]
        if not key or not value:
            return False
        with self._lock, self._con:
            self._con.execute(
                "INSERT INTO facts(key, value, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, value, self._now()),
            )
        return True

    def forget(self, key: str) -> bool:
        with self._lock, self._con:
            cur = self._con.execute("DELETE FROM facts WHERE key = ? COLLATE NOCASE", (key.strip(),))
            return cur.rowcount > 0

    def list_facts(self, limit: int = 40) -> list[tuple[str, str]]:
        with self._lock:
            return list(
                self._con.execute(
                    "SELECT key, value FROM facts ORDER BY updated_at DESC LIMIT ?", (limit,)
                )
            )

    def facts_text(self, limit: int = 30) -> str:
        facts = self.list_facts(limit)
        if not facts:
            return ""
        return "\n".join(f"- {k}: {v}" for k, v in facts)

    # ---------------- notes ----------------
    def add_note(self, text: str) -> int:
        text = (text or "").strip()
        if not text:
            return 0
        with self._lock, self._con:
            cur = self._con.execute("INSERT INTO notes(text, created_at) VALUES(?,?)", (text, self._now()))
            return int(cur.lastrowid)

    @staticmethod
    def _fts_query(q: str) -> str:
        tokens = re.findall(r"[A-Za-z0-9_']+", q or "")
        return " AND ".join('"' + t.replace('"', "") + '"' for t in tokens[:8])

    def search_notes(self, query: str = "", limit: int = 5) -> list[tuple[str, str]]:
        with self._lock:
            match = self._fts_query(query)
            if match:
                try:
                    rows = self._con.execute(
                        """SELECT n.text, n.created_at FROM notes_fts f
                           JOIN notes n ON n.id = f.rowid
                           WHERE notes_fts MATCH ? ORDER BY rank LIMIT ?""",
                        (match, limit),
                    ).fetchall()
                    if rows:
                        return rows
                except sqlite3.OperationalError:
                    pass
                # fallback to LIKE
                like = f"%{query.strip()}%"
                return self._con.execute(
                    "SELECT text, created_at FROM notes WHERE text LIKE ? ORDER BY id DESC LIMIT ?",
                    (like, limit),
                ).fetchall()
            return self._con.execute(
                "SELECT text, created_at FROM notes ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()

    def notes_count(self) -> int:
        with self._lock:
            return int(self._con.execute("SELECT COUNT(*) FROM notes").fetchone()[0])

    # ---------------- conversation history ----------------
    def add_message(self, role: str, content: str):
        content = (content or "").strip()
        if not content or role not in ("user", "assistant"):
            return
        with self._lock, self._con:
            self._con.execute(
                "INSERT INTO messages(role, content, ts) VALUES(?,?,?)",
                (role, content[:2000], self._now()),
            )
            # keep the table bounded
            self._con.execute(
                "DELETE FROM messages WHERE id <= (SELECT MAX(id) FROM messages) - 400"
            )

    def recent_messages(self, limit: int = 16, hours: int = 24) -> list[dict]:
        cutoff = (_dt.datetime.now() - _dt.timedelta(hours=hours)).isoformat(timespec="seconds")
        with self._lock:
            rows = self._con.execute(
                "SELECT role, content FROM messages WHERE ts >= ? ORDER BY id DESC LIMIT ?",
                (cutoff, limit),
            ).fetchall()
        rows.reverse()
        return [{"role": r, "content": c} for r, c in rows]

    def close(self):
        with self._lock:
            try:
                self._con.close()
            except Exception:
                pass
