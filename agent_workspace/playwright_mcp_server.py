#!/usr/bin/env python3
"""Playwright MCP Server - Dynamic content fetching and browser automation."""
import asyncio
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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
                "full_page": {"type": "boolean", "default": False, "description": "Capture full page"},
                "width": {"type": "integer", "default": 1280, "description": "Viewport width in pixels"},
                "height": {"type": "integer", "default": 720, "description": "Viewport height in pixels"}
            },
            "required": ["url"]
        }
    },
    {
        "name": "evaluate_js",
        "description": "Execute JavaScript in the context of a loaded page and return the result.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "URL to navigate to"},
                "script": {"type": "string", "description": "JavaScript code to evaluate"},
                "timeout": {"type": "integer", "default": 30, "description": "Timeout in seconds"}
            },
            "required": ["url", "script"]
        }
    },
    {
        "name": "get_links",
        "description": "Extract all links from a webpage.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "URL to fetch"},
                "timeout": {"type": "integer", "default": 30, "description": "Timeout in seconds"}
            },
            "required": ["url"]
        }
    }
]

class PlaywrightEngine:
    """Manages the Playwright browser lifecycle."""

    def __init__(self):
        self._p = None
        self._browser = None
        self._context = None

    def _launch(self):
        """Launch Playwright and Chromium. Must not use 'with' context manager."""
        from playwright.sync_api import sync_playwright
        self._p = sync_playwright().start()
        self._browser = self._p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-setuid-sandbox"]
        )
        self._context = self._browser.new_context(
            viewport={"width": 1280, "height": 720},
            user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        log.info("Browser launched successfully")

    def ensure_browser(self):
        if self._browser is None or not self._browser.is_connected():
            self._cleanup()
            self._launch()
        return self._context

    def _cleanup(self):
        try:
            if self._context:
                self._context.close()
            if self._browser:
                self._browser.close()
            if self._p:
                self._p.stop()
        except Exception as e:
            log.warning(f"Cleanup error: {e}")
        finally:
            self._p = None
            self._browser = None
            self._context = None

    def fetch_content(self, url, wait_for=None, timeout=30):
        ctx = self.ensure_browser()
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="networkidle", timeout=timeout * 1000)
            if wait_for:
                page.wait_for_selector(wait_for, timeout=timeout * 1000)
            title = page.title()
            content = page.inner_text("body")
            return {"title": title, "content": content[:10000], "url": url}
        except Exception as e:
            return {"error": str(e), "url": url}
        finally:
            page.close()

    def screenshot(self, url, full_page=False, width=1280, height=720):
        ctx = self.ensure_browser()
        page = ctx.new_page(viewport={"width": width, "height": height})
        try:
            page.goto(url, wait_until="networkidle", timeout=30000)
            path = os.path.join(tempfile.gettempdir(), f"screenshot_{int(time.time())}.png")
            page.screenshot(path=path, full_page=full_page)
            return {"path": path, "url": url, "size": os.path.getsize(path)}
        except Exception as e:
            return {"error": str(e), "url": url}
        finally:
            page.close()

    def evaluate_js(self, url, script, timeout=30):
        ctx = self.ensure_browser()
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="networkidle", timeout=timeout * 1000)
            result = page.evaluate(script)
            return {"result": result, "url": url}
        except Exception as e:
            return {"error": str(e), "url": url}
        finally:
            page.close()

    def get_links(self, url, timeout=30):
        ctx = self.ensure_browser()
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="networkidle", timeout=timeout * 1000)
            links = page.evaluate("() => Array.from(document.querySelectorAll('a[href]')).map(a => ({text: a.textContent.trim(), href: a.href}))")
            return {"links": links[:200], "total": len(links), "url": url}
        except Exception as e:
            return {"error": str(e), "url": url}
        finally:
            page.close()

class MCPHandler(BaseHTTPRequestHandler):
    """HTTP handler implementing the MCP protocol."""
    sessions = {}
    engine = PlaywrightEngine()

    def log_message(self, format, *args):
        log.debug(f"MCP: {format % args}")

    def _json_response(self, data, session_id=None):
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
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            req = json.loads(body.decode("utf-8"))
        except Exception as e:
            log.error(f"Parse error: {e}")
            try:
                self.send_error(400)
            except Exception:
                pass
            return

        method = req.get("method")
        req_id = req.get("id")

        # Handle initialize
        if method == "initialize":
            sid = f"{int(time.time()*1000)}_{os.urandom(4).hex()}"
            self.sessions[sid] = time.time()
            self._json_response({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "playwright-mcp", "version": "1.0.0"}
                }
            }, session_id=sid)
            return

        # Validate session
        sid = self.headers.get("mcp-session-id")
        if not sid or sid not in self.sessions:
            self._json_response({
                "jsonrpc": "2.0", "id": req_id,
                "error": {"code": -32600, "message": "Session required. Call initialize first."}
            })
            return
        self.sessions[sid] = time.time()

        # Handle tools/list
        if method == "tools/list":
            self._json_response({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
            return

        # Handle tools/call
        if method == "tools/call":
            params = req.get("params") or {}
            name = params.get("name")
            args = params.get("arguments") or {}
            try:
                result = self._dispatch_tool(name, args)
                self._json_response({
                    "jsonrpc": "2.0", "id": req_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(result)}]}
                })
            except Exception as e:
                log.error(f"Tool {name} error: {e}", exc_info=True)
                self._json_response({
                    "jsonrpc": "2.0", "id": req_id,
                    "result": {"content": [{"type": "text", "text": f"Error: {str(e)}"}], "isError": True}
                })
            return

        # Unknown method
        self._json_response({
            "jsonrpc": "2.0", "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"}
        })

    def _dispatch_tool(self, name, args):
        if name == "fetch_dynamic":
            return self.engine.fetch_content(
                args.get("url", ""),
                wait_for=args.get("wait_for"),
                timeout=args.get("timeout", 30)
            )
        elif name == "take_screenshot":
            return self.engine.screenshot(
                args.get("url", ""),
                full_page=args.get("full_page", False),
                width=args.get("width", 1280),
                height=args.get("height", 720)
            )
        elif name == "evaluate_js":
            return self.engine.evaluate_js(
                args.get("url", ""),
                script=args.get("script", ""),
                timeout=args.get("timeout", 30)
            )
        elif name == "get_links":
            return self.engine.get_links(
                args.get("url", ""),
                timeout=args.get("timeout", 30)
            )
        else:
            raise ValueError(f"Unknown tool: {name}")

def _cleanup_sessions():
    """Background thread to clean up stale sessions."""
    while True:
        time.sleep(300)  # every 5 minutes
        now = time.time()
        expired = [sid for sid, ts in MCPHandler.sessions.items() if now - ts > 1800]
        for sid in expired:
            del MCPHandler.sessions[sid]
        if expired:
            log.info(f"Cleaned up {len(expired)} stale session(s)")


def main():
    port = int(os.environ.get("PORT", DEFAULT_PORT))

    # Start session cleanup thread
    import threading
    cleanup_thread = threading.Thread(target=_cleanup_sessions, daemon=True)
    cleanup_thread.start()

    server = ThreadingHTTPServer(("0.0.0.0", port), MCPHandler)

    # Handle graceful shutdown
    def shutdown_handler(signum, frame):
        log.info("Shutting down Playwright MCP server...")
        MCPHandler.engine._cleanup()
        server.shutdown()
        sys.exit(0)

    signal.signal(signal.SIGTERM, shutdown_handler)
    signal.signal(signal.SIGINT, shutdown_handler)

    log.info(f"Playwright MCP server starting on port {port}")
    print(f"Playwright MCP server running on port {port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        MCPHandler.engine._cleanup()
        log.info("Server stopped")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    main()
