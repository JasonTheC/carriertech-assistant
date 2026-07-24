#!/usr/bin/env python3
"""Hybrid conversation memory for the Telegram agent bot.

Replaces the stuff-200-messages-into-every-request JSON store with a fixed
context budget:

  1. Recent window — the last N messages verbatim.
  2. Rolling digest — older messages are folded into an entity-preserving
     summary (names, emails, paths, URLs, IDs, dates, decisions are kept;
     prose is dropped) by a small LLM call in the background.
  3. FTS5 recall — the FULL history is archived in SQLite full-text search;
     each request retrieves the few old messages that match the new message,
     so exact things like emails and file paths are never lost.

The LLM used for digesting is injected as a callable so this module stays
transport-agnostic.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from typing import Any, Callable

log = logging.getLogger("chat_memory")

DIGEST_TARGET_CHARS = int(os.environ.get("TELEGRAM_DIGEST_TARGET_CHARS", "2200"))
DIGEST_BATCH_MIN = int(os.environ.get("TELEGRAM_DIGEST_BATCH_MIN", "8"))

DIGEST_SYSTEM_PROMPT = (
    "You maintain a memory digest of a long conversation. Merge the new messages into the "
    "existing digest. STRICTLY preserve every name, email address, phone number, file path, "
    "URL, ID, date, number, credential reference, and decision that appears — losing one is a "
    "failure. Drop greetings, chit-chat, and narrative prose. Output ONLY the updated digest "
    f"as terse bullet lines ('- fact'), at most {DIGEST_TARGET_CHARS} characters, nothing else."
)

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9@._/\-]{3,}")
_FTS_STOPWORDS = {
    "the", "and", "for", "you", "your", "with", "that", "this", "have", "has", "can",
    "please", "what", "when", "where", "how", "why", "who", "are", "was", "were", "will",
    "would", "could", "should", "about", "from", "into", "just", "like", "make", "made",
    "want", "need", "get", "got", "did", "does", "not", "now", "then", "them", "they",
    "there", "here", "also", "some", "any", "all", "one", "two", "use", "using",
}


class ChatMemory:
    def __init__(
        self,
        db_path: str,
        *,
        llm_chat: Callable[[list[dict[str, str]], int], str] | None = None,
        recent_window: int = 10,
    ) -> None:
        self.db_path = db_path
        self.llm_chat = llm_chat
        self.recent_window = max(2, recent_window)
        self._lock = threading.Lock()
        self._digest_locks: dict[str, threading.Lock] = {}
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_key TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    ts REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_key, id);
                CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
                    content, chat_key UNINDEXED
                );
                CREATE TABLE IF NOT EXISTS digests (
                    chat_key TEXT PRIMARY KEY,
                    digest TEXT NOT NULL,
                    last_message_id INTEGER NOT NULL,
                    updated_ts REAL NOT NULL
                );
                """
            )
            self._conn.commit()

    # -- writes ------------------------------------------------------------

    def add(self, chat_key: str, role: str, content: str) -> None:
        content = str(content or "").strip()
        if not content:
            return
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO messages(chat_key, role, content, ts) VALUES (?, ?, ?, ?)",
                (chat_key, role, content, time.time()),
            )
            self._conn.execute(
                "INSERT INTO messages_fts(rowid, content, chat_key) VALUES (?, ?, ?)",
                (cur.lastrowid, content, chat_key),
            )
            self._conn.commit()

    def reset(self, chat_key: str) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM messages_fts WHERE rowid IN (SELECT id FROM messages WHERE chat_key = ?)",
                (chat_key,),
            )
            self._conn.execute("DELETE FROM messages WHERE chat_key = ?", (chat_key,))
            self._conn.execute("DELETE FROM digests WHERE chat_key = ?", (chat_key,))
            self._conn.commit()

    # -- reads -------------------------------------------------------------

    def recent(self, chat_key: str, *, max_assistant_chars: int = 0) -> list[dict[str, str]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT role, content FROM messages WHERE chat_key = ? ORDER BY id DESC LIMIT ?",
                (chat_key, self.recent_window),
            ).fetchall()
        out: list[dict[str, str]] = []
        for role, content in reversed(rows):
            if role == "assistant" and max_assistant_chars > 0 and len(content) > max_assistant_chars:
                content = content[:max_assistant_chars] + "\n...[history entry truncated]"
            if role == "system":
                # Mid-conversation system messages (tool-call notes) break the
                # llama chat template; fold them into the preceding message.
                # Cap the folded note too — notes stored before the size guard
                # (or from long tool transcripts) can dwarf the assistant cap.
                if out:
                    prev = out[-1]["content"]
                    if max_assistant_chars > 0 and len(prev) + len(content) > max_assistant_chars:
                        keep = max_assistant_chars - len(prev) - 2
                        if keep <= 0:
                            continue
                        content = content[:keep] + "\n...[history note truncated]"
                    out[-1]["content"] += "\n\n" + content
                continue
            out.append({"role": role, "content": content})
        return out

    def get_digest(self, chat_key: str) -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT digest FROM digests WHERE chat_key = ?", (chat_key,)
            ).fetchone()
        return row[0] if row else ""

    def search(self, chat_key: str, query_text: str, *, limit: int = 4) -> list[dict[str, str]]:
        """FTS5 keyword recall over messages older than the recent window."""
        tokens = _FTS_TOKEN_RE.findall(query_text or "")
        terms = [t for t in tokens if t.lower() not in _FTS_STOPWORDS][:12]
        if not terms:
            return []
        match = " OR ".join('"' + t.replace('"', '""') + '"' for t in terms)
        with self._lock:
            boundary = self._recent_boundary(chat_key)
            try:
                rows = self._conn.execute(
                    "SELECT f.rowid, m.role, snippet(messages_fts, 0, '', '', ' … ', 48) "
                    "FROM messages_fts f JOIN messages m ON m.id = f.rowid "
                    "WHERE messages_fts MATCH ? AND f.chat_key = ? AND f.rowid < ? "
                    "ORDER BY bm25(messages_fts) LIMIT ?",
                    (match, chat_key, boundary, limit),
                ).fetchall()
            except sqlite3.OperationalError as exc:
                log.warning("FTS query failed (%s); skipping recall", exc)
                return []
        return [{"role": role, "snippet": snip} for _rowid, role, snip in rows]

    def _recent_boundary(self, chat_key: str) -> int:
        """Smallest message id inside the recent window (callers hold the lock)."""
        row = self._conn.execute(
            "SELECT MIN(id) FROM (SELECT id FROM messages WHERE chat_key = ? ORDER BY id DESC LIMIT ?)",
            (chat_key, self.recent_window),
        ).fetchone()
        return row[0] if row and row[0] is not None else 0

    # -- digest maintenance --------------------------------------------------

    def maybe_update_digest(self, chat_key: str) -> None:
        """Fold messages that scrolled out of the recent window into the digest.

        Safe to call from a background thread after every exchange; does nothing
        until at least DIGEST_BATCH_MIN messages are waiting.
        """
        if self.llm_chat is None:
            return
        digest_lock = self._digest_locks.setdefault(chat_key, threading.Lock())
        if not digest_lock.acquire(blocking=False):
            return  # a digest for this chat is already running
        try:
            with self._lock:
                boundary = self._recent_boundary(chat_key)
                row = self._conn.execute(
                    "SELECT digest, last_message_id FROM digests WHERE chat_key = ?", (chat_key,)
                ).fetchone()
                old_digest, last_id = (row[0], row[1]) if row else ("", 0)
                batch = self._conn.execute(
                    "SELECT id, role, content FROM messages "
                    "WHERE chat_key = ? AND id > ? AND id < ? ORDER BY id LIMIT 40",
                    (chat_key, last_id, boundary),
                ).fetchall()
            if len(batch) < DIGEST_BATCH_MIN:
                return

            lines = []
            for _mid, role, content in batch:
                text = content if len(content) <= 1200 else content[:1200] + "…"
                lines.append(f"{role}: {text}")
            user_block = (
                f"Existing digest:\n{old_digest or '(empty)'}\n\n"
                "New messages to merge:\n" + "\n".join(lines)
            )
            try:
                updated = self.llm_chat(
                    [
                        {"role": "system", "content": DIGEST_SYSTEM_PROMPT},
                        {"role": "user", "content": user_block},
                    ],
                    900,
                ).strip()
            except Exception as exc:
                log.warning("Digest LLM call failed for %s: %s", chat_key, exc)
                return
            if not updated:
                return
            if len(updated) > DIGEST_TARGET_CHARS * 2:
                updated = updated[: DIGEST_TARGET_CHARS * 2] + "…"
            new_last_id = batch[-1][0]
            with self._lock:
                self._conn.execute(
                    "INSERT INTO digests(chat_key, digest, last_message_id, updated_ts) "
                    "VALUES (?, ?, ?, ?) ON CONFLICT(chat_key) DO UPDATE SET "
                    "digest = excluded.digest, last_message_id = excluded.last_message_id, "
                    "updated_ts = excluded.updated_ts",
                    (chat_key, updated, new_last_id, time.time()),
                )
                self._conn.commit()
            log.info("Digest updated for %s (%d messages folded in)", chat_key, len(batch))
        finally:
            digest_lock.release()

    # -- migration -----------------------------------------------------------

    def import_json_history(self, path: str) -> int:
        """One-time import of the legacy .telegram-agent-history.json store.

        Only runs when the database has no messages yet. Returns rows imported.
        """
        with self._lock:
            existing = self._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        if existing or not path or not os.path.exists(path):
            return 0
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception as exc:
            log.warning("Could not import legacy history %s: %s", path, exc)
            return 0
        imported = 0
        if isinstance(data, dict):
            for chat_key, msgs in data.items():
                if not isinstance(msgs, list):
                    continue
                for m in msgs:
                    if isinstance(m, dict) and m.get("role") and m.get("content"):
                        self.add(chat_key, str(m["role"]), str(m["content"]))
                        imported += 1
        if imported:
            log.info("Imported %d legacy history message(s) from %s", imported, path)
        return imported
