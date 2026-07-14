#!/usr/bin/env python3
"""PDF Text Extraction MCP Server"""
import json, logging, os, time, subprocess, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("pdf_extract_mcp")
DEFAULT_PORT = 8912

TOOLS = [
    {
        "name": "extract_pdf_text",
        "description": "Extract text from a PDF file. Accepts either a local file path or a URL to download and extract.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "Local file path or URL to PDF"},
                "max_pages": {"type": "integer", "default": 100, "description": "Maximum pages to extract"}
            },
            "required": ["source"]
        }
    },
    {
        "name": "extract_pdf_metadata",
        "description": "Extract metadata from a PDF file (author, title, creation date, page count).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "Local file path or URL to PDF"}
            },
            "required": ["source"]
        }
    }
]
class PDFEngine:
    def __init__(self):
        self._ensure_deps()

    def _ensure_deps(self):
        try:
            import pdfplumber
        except ImportError:
            subprocess.run([sys.executable, "-m", "pip", "install", "pdfplumber"], check=True)

    def download_pdf(self, url):
        import requests
        r = requests.get(url, timeout=30)
        r.raise_for_status()
        path = f"/tmp/pdf_{int(time.time())}.pdf"
        with open(path, "wb") as f:
            f.write(r.content)
        return path

    def extract_text(self, source, max_pages=100):
        import pdfplumber
        if source.startswith("http"):
            path = self.download_pdf(source)
        else:
            path = source
        text = []
        with pdfplumber.open(path) as pdf:
            for i, page in enumerate(pdf.pages[:max_pages]):
                page_text = page.extract_text() or ""
                text.append(f"--- Page {i+1} ---\n{page_text}")
        return "\n\n".join(text)[:20000]

    def extract_metadata(self, source):
        import pdfplumber
        if source.startswith("http"):
            path = self.download_pdf(source)
        else:
            path = source
        with pdfplumber.open(path) as pdf:
            meta = pdf.metadata or {}
            return {
                "title": meta.get("Title", ""),
                "author": meta.get("Author", ""),
                "creator": meta.get("Creator", ""),
                "producer": meta.get("Producer", ""),
                "creation_date": meta.get("CreationDate", ""),
                "page_count": len(pdf.pages)
            }
class MCPHandler(BaseHTTPRequestHandler):
    sessions = {}
    engine = PDFEngine()

    def log_message(self, format, *args):
        pass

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
                    "serverInfo": {"name": "pdf-extract", "version": "1.0.0"}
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
                if name == "extract_pdf_text":
                    result = self.engine.extract_text(args.get("source", ""), args.get("max_pages", 100))
                elif name == "extract_pdf_metadata":
                    result = self.engine.extract_metadata(args.get("source", ""))
                else:
                    result = {"error": f"Unknown tool: {name}"}
                self._json({
                    "jsonrpc": "2.0", "id": req_id,
                    "result": {"content": [{"type": "text", "text": str(result)}]}
                })
            except Exception as e:
                log.error(f"Tool error: {e}", exc_info=True)
                self._json({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": f"Error: {str(e)}"}], "isError": True}})
            return
        self._json({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})

def main():
    port = int(os.environ.get("PORT", DEFAULT_PORT))
    server = ThreadingHTTPServer(("0.0.0.0", port), MCPHandler)
    log.info(f"PDF Extract MCP server starting on port {port}")
    print(f"PDF Extract MCP server running on port {port}", flush=True)
    server.serve_forever()

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()