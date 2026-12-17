"""SQLite anti-repeat history and long-term semantic memory store."""

from __future__ import annotations

import contextlib
import math
import re
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Iterator


def _tokenize(text: str) -> list[str]:
    """Tokenize Chinese bigrams + English/digit words for lightweight pure-Python recall."""
    lowered = text.lower()
    words = re.findall(r"[a-z0-9_]+", lowered)
    cjk_chars = re.findall(r"[\u4e00-\u9fff]", lowered)
    bigrams = [cjk_chars[i] + cjk_chars[i + 1] for i in range(len(cjk_chars) - 1)]
    return words + cjk_chars + bigrams


class MemoryStore:
    """Persists recent encouragements and durable user facts to avoid repetition."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS interactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'assistant',
                    category TEXT NOT NULL,
                    action TEXT NOT NULL,
                    text TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    fact TEXT NOT NULL UNIQUE,
                    importance INTEGER NOT NULL DEFAULT 3
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS daily_stats (
                    day TEXT PRIMARY KEY,
                    encouragements INTEGER NOT NULL DEFAULT 0,
                    focus_minutes INTEGER NOT NULL DEFAULT 0
                )
                """
            )

    def recent_texts(self, limit: int = 8) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT text FROM interactions WHERE role = 'assistant' ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [r[0] for r in rows]

    def recent_chat_messages(self, limit: int = 10) -> list[dict[str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT role, text FROM interactions ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [{"role": r[0], "content": r[1]} for r in reversed(rows)]

    def record_interaction(
        self,
        category: str,
        action: str,
        text: str,
        role: str = "assistant",
        focus_minutes_add: int = 0,
    ) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        day = datetime.now().strftime("%Y-%m-%d")
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO interactions (created_at, role, category, action, text) VALUES (?, ?, ?, ?, ?)",
                (now, role, category, action, text),
            )
            if role == "assistant":
                conn.execute(
                    """
                    INSERT INTO daily_stats (day, encouragements, focus_minutes)
                    VALUES (?, 1, ?)
                    ON CONFLICT(day) DO UPDATE SET
                        encouragements = encouragements + 1,
                        focus_minutes = focus_minutes + excluded.focus_minutes
                    """,
                    (day, focus_minutes_add),
                )
            conn.execute(
                "DELETE FROM interactions WHERE id NOT IN (SELECT id FROM interactions ORDER BY id DESC LIMIT 50)"
            )

    def add_memory(self, fact: str, importance: int = 3) -> bool:
        """Insert a durable fact unless a near-duplicate already exists."""
        fact = fact.strip()
        if not fact:
            return False
        now = datetime.now().isoformat(timespec="seconds")
        new_tokens = set(_tokenize(fact))
        with self._connect() as conn:
            existing = conn.execute("SELECT id, fact, importance FROM memories ORDER BY id DESC LIMIT 100").fetchall()
            for mem_id, old_fact, old_imp in existing:
                if old_fact == fact:
                    return False
                old_tokens = set(_tokenize(old_fact))
                if new_tokens and old_tokens:
                    jaccard = len(new_tokens & old_tokens) / len(new_tokens | old_tokens)
                    if jaccard >= 0.72:
                        if importance > old_imp:
                            conn.execute("UPDATE memories SET importance = ? WHERE id = ?", (min(5, importance), mem_id))
                        return False
            conn.execute(
                "INSERT OR IGNORE INTO memories (created_at, fact, importance) VALUES (?, ?, ?)",
                (now, fact, max(1, min(5, importance))),
            )
            conn.execute(
                "DELETE FROM memories WHERE id NOT IN (SELECT id FROM memories ORDER BY importance DESC, id DESC LIMIT 20)"
            )
        return True

    def recall_memories(self, query: str, limit: int = 5) -> list[str]:
        """Retrieve top relevant long-term memories using pure-Python BM25-like scoring."""
        with self._connect() as conn:
            rows = conn.execute("SELECT id, fact, importance FROM memories ORDER BY id DESC LIMIT 200").fetchall()
        if not rows:
            return []

        q_tokens = set(_tokenize(query))
        if not q_tokens:
            return [r[1] for r in rows[:limit]]

        scored: list[tuple[float, str]] = []
        total_docs = len(rows)
        doc_tokens_list = [(_tokenize(r[1]), r[1], r[2]) for r in rows]
        df: Counter[str] = Counter()
        for tokens, _, _ in doc_tokens_list:
            for t in set(tokens):
                df[t] += 1

        for tokens, fact, importance in doc_tokens_list:
            tf = Counter(tokens)
            score = 0.0
            for qt in q_tokens:
                if tf[qt] > 0:
                    idf = math.log(1 + (total_docs - df[qt] + 0.5) / (df[qt] + 0.5))
                    score += idf * (1 + math.log(tf[qt]))
            score += importance * 0.15
            if score > 0:
                scored.append((score, fact))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [fact for _, fact in scored[:limit]]

    def today_summary(self) -> dict[str, int]:
        day = datetime.now().strftime("%Y-%m-%d")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT encouragements, focus_minutes FROM daily_stats WHERE day = ?",
                (day,),
            ).fetchone()
        if not row:
            return {"encouragements": 0, "focus_minutes": 0}
        return {"encouragements": row[0], "focus_minutes": row[1]}
