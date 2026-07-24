#!/usr/bin/env python3
"""
MCP-compatible DuckDuckGo web search endpoint.

Keyless web search (no API key, no per-day quota) via the `ddgs` library.
Speaks the same MCP JSON-RPC 2.0 dialect as the other CarrierTech MCP servers
(initialize / tools/list / tools/call over an /mcp endpoint with SSE for the
initialize handshake), so the agent's MCPClient can load it directly.

Exposes one tool: `ddg_search`.
"""
from __future__ import annotations

import argparse
import json
import logging
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

log = logging.getLogger("web_search_mcp")

DEFAULT_PORT = 8908
SESSION_TIMEOUT = 30 * 60

TOOLS = [
    {
        "name": "ddg_search",
        "description": (
            "Search the web with DuckDuckGo (keyless, no quota). Returns a "
            "numbered list of results, each with title, URL, and snippet. Use "
            "this to find current information, research topics, look up people, "
            "companies, prices, or answer factual questions. To read a result "
            "page in full, pass its URL to one of the fetch tools."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query, e.g. 'Nvidia CEO 2025'.",
                },
                "max_results": {
                    "type": "integer",
                    "default": 8,
                    "description": "Number of results to return (1-20).",
                },
                "timelimit": {
                    "type": "string",
                    "enum": ["d", "w", "m", "y"],
                    "description": (
                        "Optional recency filter: d=past day, w=past week, "
                        "m=past month, y=past year. Use for 'latest'/'recent' queries."
                    ),
                },
                "region": {
                    "type": "string",
                    "description": "Optional region code, e.g. 'us-en', 'uk-en'. Default 'wt-wt'.",
                },
            },
            "required": ["query"],
        },
    }
]


def _get_ddgs_class():
    """Return the DDGS class, preferring the current `ddgs` package and falling
    back to the legacy `duckduckgo_search` name."""
    try:
        from ddgs import DDGS  # type: ignore
        return DDGS
    except Exception:
        from duckduckgo_search import DDGS  # type: ignore
        return DDGS


def ddg_search(query: str, max_results: int = 8, timelimit: str | None = None,
               region: str | None = None) -> list[dict[str, str]]:
    """Run a DuckDuckGo text search and normalize the results."""
    DDGS = _get_ddgs_class()
    kwargs: dict[str, Any] = {"max_results": max_results}
    if timelimit:
        kwargs["timelimit"] = timelimit
    if region:
        kwargs["region"] = region
    results = list(DDGS().text(query, **kwargs))
    normalized: list[dict[str, str]] = []
    for r in results:
        normalized.append(
            {
                "title": str(r.get("title", "")),
                "url": str(r.get("href", "") or r.get("url", "")),
                "snippet": str(r.get("body", "") or r.get("snippet", "")),
            }
        )
    return normalized


class WebSearchMCPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    sessions: dict[str, float] = {}

    def do_OPTIONS(self) -> None:
        if self.path != "/mcp":
            self.send_error(404)
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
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

    def do_DELETE(self) -> None:
        if self.path != "/mcp":
            self.send_error(404)
            return
        sid = self.headers.get("mcp-session-id")
        if not sid or sid not in self.sessions:
            self._rpc_error(400, -32600, "valid mcp-session-id required", None)
            return
        self.sessions.pop(sid, None)
        self.send_response(200)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:
        if self.path != "/mcp":
            self.send_error(404)
            return
        self._purge_sessions()

        try:
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            req = json.loads(body.decode("utf-8"))
        except Exception:
            self._rpc_error(400, -32700, "Parse error", None)
            return

        method = req.get("method")
        req_id = req.get("id")

        if method == "initialize":
            sid = str(uuid.uuid4())
            self.sessions[sid] = time.time()
            self._sse({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {"resources": {}, "tools": {}},
                    "serverInfo": {"name": "web-search-mcp", "version": "2.0.0"},
                },
            }, session_id=sid)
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
            self._json({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
            return

        if method == "tools/call":
            params = req.get("params") or {}
            name = params.get("name")
            args = params.get("arguments") or {}
            if name != "ddg_search":
                self._tool_error(req_id, f"Error: unknown tool: {name}")
                return
            self._do_search(req_id, args)
            return

        self._rpc_error(400, -32601, f"Method not found: {method}", req_id)

    def _do_search(self, req_id: Any, args: dict[str, Any]) -> None:
        query = str(args.get("query") or "").strip()
        if not query:
            self._tool_error(req_id, "No query provided.")
            return
        try:
            max_results = int(args.get("max_results", 8))
        except (TypeError, ValueError):
            max_results = 8
        max_results = max(1, min(max_results, 20))
        timelimit = args.get("timelimit") or None
        region = args.get("region") or None

        try:
            results = ddg_search(query, max_results, timelimit, region)
        except Exception as exc:
            log.error("Search error: %s", exc, exc_info=True)
            self._tool_error(req_id, f"DuckDuckGo search failed: {exc}")
            return

        if not results:
            self._tool_error(
                req_id,
                f"No results for '{query}'. Try a different query or broaden it.",
                is_error=False,
            )
            return

        lines = [f"DuckDuckGo results for '{query}' ({len(results)}):"]
        for i, r in enumerate(results, 1):
            lines.append(f"{i}. {r['title']}")
            lines.append(f"   {r['url']}")
            if r["snippet"]:
                lines.append(f"   {r['snippet']}")
        self._json({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": "\n".join(lines)}],
                "isError": False,
            },
        })

    def _tool_error(self, req_id: Any, message: str, *, is_error: bool = True) -> None:
        self._json({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"content": [{"type": "text", "text": message}], "isError": is_error},
        })

    def _json(self, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _sse(self, payload: dict[str, Any], *, session_id: str | None = None) -> None:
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

    def _rpc_error(self, status: int, code: int, message: str, req_id: Any) -> None:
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

    def log_message(self, format: str, *args: object) -> None:
        return


def main() -> None:
    parser = argparse.ArgumentParser(description="DuckDuckGo web search MCP server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    server = ThreadingHTTPServer((args.host, args.port), WebSearchMCPHandler)
    log.info("Web Search (DuckDuckGo) MCP listening on %s:%d", args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
