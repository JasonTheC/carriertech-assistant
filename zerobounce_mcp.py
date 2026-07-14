#!/usr/bin/env python3
"""
MCP-compatible ZeroBounce email validation endpoint.
"""
from __future__ import annotations

import argparse
import json
import logging
import time
import uuid
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

log = logging.getLogger("zerobounce_mcp")

API_BASE = "https://api.zerobounce.net/v2 validate"

TOOLS = [
    {
        "name": "zerobounce_validate_email",
        "description": (
            "Validate one or more email addresses using ZeroBounce API. "
            "Returns status, sub-status, account, domain, and other details "
            "for each email. Pass a single email string or a list of emails."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "emails": {
                    "oneOf": [
                        {"type": "string"},
                        {"type": "array", "items": {"type": "string"}}
                    ],
                    "description": "Single email address or array of email addresses to validate."
                },
                "api_key": {
                    "type": "string",
                    "description": "ZeroBounce API key (optional if already configured on server)."
                }
            },
            "required": ["emails"],
        },
    }
]

SESSION_TIMEOUT = 30 * 60
DEFAULT_API_KEY = "794fc2be8cad4dc08be4b4a203b1b540"


def validate_email(email: str, api_key: str) -> dict:
    """Call ZeroBounce API for a single email."""
    url = f"https://api.zerobounce.net/v2/validate?api_key={api_key}&email={urllib.request.quote(email)}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "CarrierTech-MCP/1.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace") if hasattr(e, "read") else str(e)
        return {"_error": True, "_http_code": e.code, "_body": body}
    except Exception as e:
        return {"_error": True, "_exception": str(e)}



class ZeroBounceMCPHandler(BaseHTTPRequestHandler):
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
                    "serverInfo": {"name": "zerobounce-mcp", "version": "1.0.0"},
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
            if name != "zerobounce_validate_email":
                self._json({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"Error: unknown tool: {name}"}],
                        "isError": True,
                    },
                })
                return
            self._do_validate(req_id, args)
            return

        self._rpc_error(400, -32601, f"Method not found: {method}", req_id)


    def _do_validate(self, req_id: Any, args: dict[str, Any]) -> None:
        emails_raw = args.get("emails")
        # Handle JSON-encoded string (MCP may pass the whole array as a single string)
        if isinstance(emails_raw, str):
            import json as _j
            try:
                parsed = _j.loads(emails_raw)
                if isinstance(parsed, list):
                    emails = [str(e).strip() for e in parsed if str(e).strip()]
                else:
                    emails = [e.strip() for e in emails_raw.split(",") if e.strip()]
            except json.JSONDecodeError:
                emails = [e.strip() for e in emails_raw.split(",") if e.strip()]
        elif isinstance(emails_raw, list):
            emails = [str(e).strip() for e in emails_raw if str(e).strip()]
        else:
            self._tool_error(req_id, "Invalid emails parameter — pass a string or array of strings.")
            return

        if not emails:
            self._tool_error(req_id, "No emails provided.")
            return

        api_key = args.get("api_key", DEFAULT_API_KEY) or DEFAULT_API_KEY

        results = []
        for email in emails:
            result = validate_email(email, api_key)
            results.append({"email": email, **result})
            time.sleep(0.5)  # rate limit courtesy

        lines = []
        for r in results:
            email = r.pop("email")
            if r.get("_error"):
                lines.append(f"  {email}: ERROR — {r}")
            else:
                status = r.get("status", "unknown")
                address = r.get("address", email)
                domain = r.get("domain", "")
                substatus = r.get("substatus", "")
                account = r.get("account", "")
                free_email = r.get("free_email", "")
                did_you_mean = r.get("did_you_mean", "")
                lines.append(f"  {email}:")
                lines.append(f"    Status: {status}")
                if substatus:
                    lines.append(f"    Sub-status: {substatus}")
                lines.append(f"    Address: {address}")
                lines.append(f"    Domain: {domain}")
                lines.append(f"    Account: {account}")
                lines.append(f"    Free Email: {free_email}")
                if did_you_mean:
                    lines.append(f"    Did you mean: {did_you_mean}")
                lines.append(f"    Processed At: {r.get('processed_at', '')}")

        self._json({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": f"ZeroBounce Results ({len(results)} emails):\n" + "\n".join(lines)}],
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
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    port = 8910
    server = ThreadingHTTPServer(("127.0.0.1", port), ZeroBounceMCPHandler)
    log.info("ZeroBounce MCP listening on 127.0.0.1:%d", port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
