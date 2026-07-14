#!/usr/bin/env python3
"""Playwright Dynamic Content MCP Server"""
import asyncio, json, logging, os, time, subprocess, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from concurrent.futures import ThreadPoolExecutor

log = logging.getLogger("playwright_mcp")
DEFAULT_PORT = 8911

TOOLS = [
    {
        "name": "fetch_dynamic",
        "description": "Fetch content from JavaScript-heavy or dynamic websites using Playwright. Use for SPAs, sites with lazy-loaded content, or when fetch_readable misses content.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "URL to fetch"},
                "wait_for": {"type": "string", "description": "CSS selector to wait for before extracting content"},
                "timeout": {"type": "integer", "default": 30, "description": "Timeout in seconds"}
            },
            "required": ["url"]
        }
    },
    {
        "name": "take_screenshot",
        "description": "Take a screenshot of a webpage and return the image path.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "URL to screenshot"},
                "full_page": {"type": "boolean", "default": False, "description": "Capture full page"}
            },
            "required": ["url"]
        }
    }
]
class PlaywrightEngine:
    def __init__(self):
        self.initialized = False
        self.browser = None
        self.context = None

    def ensure_browser(self):
        if not self.initialized:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                self.browser = p.chromium.launch(headless=True)
                self.context = self.browser.new_context()
                self.initialized = True
        return self.context

    def fetch_content(self, url, wait_for=None, timeout=30):
        ctx = self.ensure_browser()
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="networkidle", timeout=timeout*1000)
            if wait_for:
                page.wait_for_selector(wait_for, timeout=timeout*1000)
            title = page.title()
            content = page.inner_text("body")
            return {"title": title, "content": content[:8000], "url": url}
        except Exception as e:
            return {"error": str(e), "url": url}
        finally:
            page.close()

    def screenshot(self, url, full_page=False):
        ctx = self.ensure_browser()
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="networkidle", timeout=30000)
            path = f"/tmp/screenshot_{int(time.time())}.png"
            page.screenshot(path=path, full_page=full_page)
            return {"path": path, "url": url}
        except Exception as e:
            return {"error": str(e), "url": url}
        finally:
            page.close()
class MCPHandler(BaseHTTPRequestHandler):
    sessions = {}
    engine = PlaywrightEngine()

    def log_message(self, format, *args):
        log.debug(f"MCP: {format % args}")

    def _json(self, data, session_id=None):
        body = json.dumps(data).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if session_id:
            self.send_header("mcp-session-id", session_id)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        try:
            if self.path != "/mcp":
                self.send_error(404)
                return
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            req = json.loads(body.decode("utf-8"))
        except Exception as e:
            log.error(f"Parse error: {e}")
            try: self.send_error(400)
            except: pass
            return

        method = req.get("method")
        req_id = req.get("id")

        if method == "initialize":
            sid = str(time.time()).replace(".", "") + str(id(req))[:8]
            self.sessions[sid] = time.time()
            self._json({
                "jsonrpc": "2.0", "id": req_id,
                "result": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "playwright-dynamic", "version": "1.0.0"}
                }
            }, session_id=sid)
            return
        sid = self.headers.get("mcp-session-id")
        if not sid or sid not in self.sessions:
            self._json({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Session required"}})
            return
        self.sessions[sid] = time.time()

        if method == "tools/list":
            self._json({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
            return

        if method == "tools/call":
            params = req.get("params") or {}
            name = params.get("name")
            args = params.get("arguments") or {}
            try:
                if name == "fetch_dynamic":
                    result = self.engine.fetch_content(args.get("url", ""), args.get("wait_for"), args.get("timeout", 30))
                elif name == "take_screenshot":
                    result = self.engine.screenshot(args.get("url", ""), args.get("full_page", False))
                else:
                    result = {"error": f"Unknown tool: {name}"}
                self._json({
                    "jsonrpc": "2.0", "id": req_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(result)}]}
                })
            except Exception as e:
                log.error(f"Tool error: {e}", exc_info=True)
                self._json({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": f"Error: {str(e)}"}], "isError": True}})
            return
        self._json({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})

def main():
    port = int(os.environ.get("PORT", DEFAULT_PORT))
    server = ThreadingHTTPServer(("0.0.0.0", port), MCPHandler)
    log.info(f"Playwright MCP server starting on port {port}")
    print(f"Playwright MCP server running on port {port}", flush=True)
    server.serve_forever()

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()