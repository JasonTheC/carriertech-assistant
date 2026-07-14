#!/usr/bin/env python3
"""MCP server exposing the CarrierTech RAG (ChromaDB) knowledge base as a tool.

Tool:
  rag_query - Semantic search over Google Drive documents synced into the local
              vector store (workspace/carriertech_rag).

Run under workspace/rag_venv (chromadb + sentence-transformers live there):
    workspace/rag_venv/bin/python rag_mcp.py --host 0.0.0.0 --port 8906

The heavy RAGPipeline (embeddings + ChromaDB) is initialised lazily on the first
query, so the server starts fast and a missing/broken index never blocks the MCP
handshake (a failed query returns an honest error instead of crashing).
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

_AGENT_DIR = Path(__file__).resolve().parent
_RAG_DIR = _AGENT_DIR / "workspace" / "carriertech_rag"
if str(_RAG_DIR) not in sys.path:
    sys.path.insert(0, str(_RAG_DIR))

DEFAULT_PORT = 8906
SESSION_TIMEOUT = 30 * 60
MAX_RESULT_CHARS = 12_000

log = logging.getLogger("rag_mcp")

_pipeline = None
_pipeline_lock = threading.Lock()
_pipeline_error: str | None = None


def _get_pipeline():
    """Lazily build the RAG pipeline. Raises on failure; caller reports honestly."""
    global _pipeline, _pipeline_error
    if _pipeline is not None:
        return _pipeline
    with _pipeline_lock:
        if _pipeline is not None:
            return _pipeline
        try:
            from pipeline import RAGPipeline

            _pipeline = RAGPipeline(base_dir=str(_RAG_DIR))
            log.info("RAG pipeline initialised (base_dir=%s)", _RAG_DIR)
        except Exception as exc:
            _pipeline_error = f"{type(exc).__name__}: {exc}"
            log.exception("Failed to initialise RAG pipeline")
            raise
    return _pipeline


TOOLS = [
    {
        "name": "rag_query",
        "description": (
            "Semantic search over the CarrierTech knowledge base (Google Drive documents synced "
            "into the local vector store). Use this to find relevant existing materials, prior "
            "decisions, proposals, budgets, or notes. Returns matching passages with source "
            "filenames and relevance scores. Prefer this for 'do we have anything on X' lookups."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "Natural-language query."},
                "top_k": {
                    "type": "integer",
                    "default": 5,
                    "minimum": 1,
                    "maximum": 20,
                    "description": "Number of passages to return (default 5).",
                },
            },
            "required": ["question"],
        },
    }
]


class RagMCPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    sessions: dict[str, float] = {}

    def do_OPTIONS(self) -> None:  # noqa: N802
        if self.path != "/mcp":
            self.send_error(404)
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._json(200, {"ok": True, "server": "rag-mcp", "pipeline_loaded": _pipeline is not None})
            return
        if self.path != "/mcp":
            self.send_error(404)
            return
        sid = self.headers.get("mcp-session-id")
        if not sid or sid not in self.sessions:
            self._rpc_error(400, -32600, "valid mcp-session-id required", None)
            return
        self.sessions[sid] = time.time()
        body = b": connected\n\n"
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_DELETE(self) -> None:  # noqa: N802
        if self.path != "/mcp":
            self.send_error(404)
            return
        sid = self.headers.get("mcp-session-id")
        self.sessions.pop(sid, None)
        self.send_response(200)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        if self.path == "/add":
            self._handle_add()
            return
        if self.path != "/mcp":
            self.send_error(404)
            return
        self._purge_sessions()
        try:
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            req = json.loads(raw.decode("utf-8"))
        except Exception:
            self._rpc_error(400, -32700, "Parse error", None)
            return

        method = req.get("method")
        req_id = req.get("id")

        if method == "initialize":
            sid = str(uuid.uuid4())
            self.sessions[sid] = time.time()
            self._sse(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "rag-mcp", "version": "0.1.0"},
                    },
                },
                session_id=sid,
            )
            return

        sid = self.headers.get("mcp-session-id")
        if not sid or sid not in self.sessions:
            self._rpc_error(400, -32600, "expected initialize or valid session ID", None)
            return
        self.sessions[sid] = time.time()

        if method == "notifications/initialized":
            self.send_response(202)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if method == "tools/list":
            self._json(200, {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
            return

        if method == "tools/call":
            params = req.get("params") or {}
            name = params.get("name")
            args = params.get("arguments") or {}
            if name == "rag_query":
                self._tool_result(req_id, self._rag_query(args))
            else:
                self._tool_result(req_id, f"Error: unknown tool: {name}", error=True)
            return

        self._rpc_error(400, -32601, f"Method not found: {method}", req_id)

    def _rag_query(self, args) -> str:
        question = str(args.get("question", "")).strip()
        if not question:
            return "Error: 'question' is required."
        top_k = max(1, min(20, int(args.get("top_k", 5) or 5)))
        try:
            p = _get_pipeline()
        except Exception:
            return f"[rag unavailable - index did not initialise: {_pipeline_error}]"
        try:
            results = p.query(question, top_k=top_k)
        except Exception as exc:
            log.exception("rag_query failed")
            return f"[rag query error: {type(exc).__name__}: {exc}]"
        if not results:
            return f"No matching passages found for: {question}"
        lines = [f"Found {len(results)} passage(s) for {question!r} (top_k={top_k}):"]
        for i, r in enumerate(results, 1):
            score = r.get("score")
            meta = r.get("metadata") or {}
            src = meta.get("source_file") or meta.get("source") or "?"
            head = f"[{i}] (score {score}) {src}" if score is not None else f"[{i}] {src}"
            lines.append(head)
            lines.append(str(r.get("content", "")).strip())
        out = "\n".join(lines)
        if len(out) > MAX_RESULT_CHARS:
            out = out[:MAX_RESULT_CHARS] + "\n...[truncated]"
        return out

    def _handle_add(self) -> None:
        """Incrementally index a document (used by the task ledger for summaries).

        POST {text, source, metadata} -> chunks/embeds/adds to the collection.
        No MCP handshake required; this is a plain REST endpoint.
        """
        try:
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            self._json(400, {"ok": False, "error": "invalid JSON"})
            return
        text = str(data.get("text", "")).strip()
        if not text:
            self._json(400, {"ok": False, "error": "'text' is required"})
            return
        source = str(data.get("source", "added_document"))
        base_meta = data.get("metadata") or {}
        base_meta.setdefault("source_file", source)
        try:
            p = _get_pipeline()
            try:
                from pipeline import chunk_text

                chunks = chunk_text(text) or [text]
            except Exception:
                chunks = [text]
            ids = [f"{source}_{i}" for i in range(len(chunks))]
            metas = [dict(base_meta, chunk_index=i) for i in range(len(chunks))]
            added = p.vector_store.add_documents(chunks, metas, ids)
            self._json(200, {"ok": True, "chunks_added": added})
        except Exception as exc:
            log.exception("rag /add failed")
            self._json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})

    # ---- response helpers ----

    def _tool_result(self, req_id, text, *, error=False) -> None:
        self._json(
            200,
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": text}], "isError": error},
            },
        )

    def _json(self, status, payload) -> None:
        encoded = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _sse(self, payload, *, session_id=None) -> None:
        data = f"event: message\ndata: {json.dumps(payload, ensure_ascii=True)}\n\n".encode()
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        if session_id:
            self.send_header("mcp-session-id", session_id)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _rpc_error(self, status, code, message, req_id) -> None:
        payload = {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}
        encoded = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _cors(self) -> None:
        origin = self.headers.get("Origin") or "*"
        req_h = self.headers.get("Access-Control-Request-Headers") or "accept, content-type, mcp-session-id"
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", req_h)
        self.send_header("Access-Control-Expose-Headers", "mcp-session-id, content-type")
        self.send_header("Vary", "Origin, Access-Control-Request-Headers")

    @classmethod
    def _purge_sessions(cls) -> None:
        now = time.time()
        for sid in [k for k, v in list(cls.sessions.items()) if now - v > SESSION_TIMEOUT]:
            cls.sessions.pop(sid, None)

    def log_message(self, format, *args):  # noqa: A002
        return


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="MCP server exposing the CarrierTech RAG knowledge base.")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    return p.parse_args()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = parse_args()
    server = ThreadingHTTPServer((args.host, args.port), RagMCPHandler)
    log.info("RAG MCP listening on %s:%d (pipeline loads on first query)", args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
