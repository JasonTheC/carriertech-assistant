#!/usr/bin/env python3
"""Durable task ledger: structured summaries of completed tasks that future
agents (and the framing phase) can recall for context.

Each completed task is recorded as:
  request, summary, status, files_touched, decisions, open_items

Retrieval is keyword (FTS5) for the framing/recall path, and each entry is also
pushed into the RAG vector store (via the rag_mcp /add endpoint) so semantic
search surfaces past work too. Both writes are best-effort and never raise into
the request path.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from urllib import error, request

log = logging.getLogger("task_ledger")

DEFAULT_DB_PATH = os.environ.get(
    "CARRIERTECH_TASK_LEDGER_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), ".task-ledger.sqlite3"),
)
DEFAULT_RAG_ADD_URL = os.environ.get("CARRIERTECH_RAG_ADD_URL", "http://127.0.0.1:8906/add")

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9@._/\-]{3,}")
_FTS_STOPWORDS = {
    "the", "and", "for", "you", "your", "with", "that", "this", "have", "has", "can",
    "please", "what", "when", "where", "how", "why", "who", "are", "was", "were", "will",
    "would", "could", "should", "about", "from", "into", "just", "like", "make", "made",
    "want", "need", "get", "got", "did", "does", "not", "now", "then", "them", "they",
    "there", "here", "also", "some", "any", "all", "one", "two", "use", "using", "task",
}


class TaskLedger:
    def __init__(self, db_path: str = DEFAULT_DB_PATH, rag_add_url: str | None = DEFAULT_RAG_ADD_URL) -> None:
        self.db_path = db_path
        self.rag_add_url = rag_add_url
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS task_summaries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    chat_key TEXT,
                    request TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    status TEXT,
                    files_touched TEXT,
                    decisions TEXT,
                    open_items TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_tasks_ts ON task_summaries(ts DESC);
                CREATE VIRTUAL TABLE IF NOT EXISTS task_summaries_fts USING fts5(
                    request, summary, content='task_summaries', content_rowid='id'
                );
                """
            )
            self._conn.commit()

    # -- writes ------------------------------------------------------------

    def record(
        self,
        *,
        chat_key: str | None,
        request: str,
        summary: str,
        status: str = "done",
        files_touched: list[str] | None = None,
        decisions: list[str] | None = None,
        open_items: list[str] | None = None,
    ) -> int | None:
        request = (request or "").strip()
        summary = (summary or "").strip()
        if not request or not summary:
            return None
        files_touched = files_touched or []
        decisions = decisions or []
        open_items = open_items or []
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO task_summaries(ts, chat_key, request, summary, status, files_touched, decisions, open_items) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    time.time(),
                    chat_key,
                    request[:2000],
                    summary[:4000],
                    status[:40],
                    json.dumps(files_touched)[:2000],
                    json.dumps(decisions)[:2000],
                    json.dumps(open_items)[:2000],
                ),
            )
            rowid = cur.lastrowid
            self._conn.execute(
                "INSERT INTO task_summaries_fts(rowid, request, summary) VALUES (?, ?, ?)",
                (rowid, request, summary),
            )
            self._conn.commit()

        # Best-effort push into the RAG vector store for semantic recall.
        self._index_to_rag(request, summary, status, files_touched, decisions, open_items, rowid)
        log.info("Recorded task summary #%s (%s)", rowid, status)
        return rowid

    def _index_to_rag(self, request, summary, status, files_touched, decisions, open_items, rowid) -> None:
        if not self.rag_add_url:
            return
        doc_lines = [f"# Task: {request}", f"Status: {status}", "", summary]
        if files_touched:
            doc_lines.append("Files/IDs touched: " + ", ".join(files_touched))
        if decisions:
            doc_lines.append("Decisions: " + "; ".join(decisions))
        if open_items:
            doc_lines.append("Open items: " + "; ".join(open_items))
        doc = "\n".join(doc_lines)
        payload = json.dumps(
            {"text": doc, "source": f"task_summary_{rowid}", "metadata": {"type": "task_summary"}}
        ).encode("utf-8")
        req = request.Request(self.rag_add_url, data=payload, method="POST")
        req.add_header("Content-Type", "application/json")
        try:
            with request.urlopen(req, timeout=10) as resp:
                resp.read()
        except Exception as exc:
            # RAG optional/offline — not fatal. Common when the stack hasn't
            # started the rag_mcp yet.
            log.debug("RAG index push skipped for task #%s: %s", rowid, exc)

    # -- reads -------------------------------------------------------------

    def search(self, query_text: str, *, limit: int = 3) -> list[dict]:
        """Keyword recall of past task summaries relevant to a new request."""
        tokens = _FTS_TOKEN_RE.findall(query_text or "")
        terms = [t for t in tokens if t.lower() not in _FTS_STOPWORDS][:12]
        if not terms:
            return []
        match = " OR ".join('"' + t.replace('"', '""') + '"' for t in terms)
        with self._lock:
            try:
                rows = self._conn.execute(
                    "SELECT s.ts, s.request, s.summary, s.status "
                    "FROM task_summaries_fts f JOIN task_summaries s ON s.id = f.rowid "
                    "WHERE task_summaries_fts MATCH ? "
                    "ORDER BY bm25(task_summaries_fts) LIMIT ?",
                    (match, limit),
                ).fetchall()
            except sqlite3.OperationalError as exc:
                log.warning("Task ledger FTS query failed (%s); skipping recall", exc)
                return []
        out = []
        for ts, req, summary, status in rows:
            out.append(
                {
                    "ts": ts,
                    "request": req,
                    "summary": (summary or "").strip(),
                    "status": status or "",
                }
            )
        return out

    def recent(self, *, limit: int = 5) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, request, summary, status FROM task_summaries ORDER BY ts DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [{"ts": ts, "request": req, "summary": s, "status": st} for ts, req, s, st in rows]


# Module-level singleton helpers (optional convenience for callers that don't
# want to thread an instance through, e.g. the orchestrator via agent.task_ledger).
_singleton: TaskLedger | None = None
_singleton_lock = threading.Lock()


def get_ledger() -> TaskLedger:
    global _singleton
    if _singleton is None:
        with _singleton_lock:
            if _singleton is None:
                _singleton = TaskLedger()
    return _singleton
