#!/usr/bin/env python3
"""OCR/Image Text Extraction MCP Server"""
import json, logging, os, time, subprocess, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("ocr_mcp")
DEFAULT_PORT = 8915

TOOLS = [
    {
        "name": "ocr_extract_text",
        "description": "Extract text from an image file using OCR. Supports PNG, JPG, TIFF formats.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_path": {"type": "string", "description": "Path to the image file"},
                "language": {"type": "string", "default": "eng", "description": "Language code for OCR"}
            },
            "required": ["image_path"]
        }
    },
    {
        "name": "ocr_from_url",
        "description": "Extract text from an image at a URL using OCR.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "URL to the image"},
                "language": {"type": "string", "default": "eng", "description": "Language code for OCR"}
            },
            "required": ["url"]
        }
    }
]
class OCREngine:
    def __init__(self):
        self._ensure_deps()

    def _ensure_deps(self):
        try:
            import pytesseract
            from PIL import Image
        except ImportError:
            subprocess.run([sys.executable, "-m", "pip", "install", "pytesseract", "Pillow"], check=True)

    def extract_text(self, image_path, language="eng"):
        import pytesseract
        from PIL import Image
        img = Image.open(image_path)
        text = pytesseract.image_to_string(img, lang=language)
        return {"text": text.strip(), "source": image_path}

    def extract_from_url(self, url, language="eng"):
        import requests
        r = requests.get(url, timeout=30)
        r.raise_for_status()
        path = f"/tmp/ocr_{int(time.time())}.png"
        with open(path, "wb") as f:
            f.write(r.content)
        return self.extract_text(path, language)
class MCPHandler(BaseHTTPRequestHandler):
    sessions = {}
    engine = OCREngine()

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
                    "serverInfo": {"name": "ocr-extract", "version": "1.0.0"}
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
                if name == "ocr_extract_text":
                    result = self.engine.extract_text(args["image_path"], args.get("language", "eng"))
                elif name == "ocr_from_url":
                    result = self.engine.extract_from_url(args["url"], args.get("language", "eng"))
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
    log.info(f"OCR MCP server starting on port {port}")
    print(f"OCR MCP server running on port {port}", flush=True)
    server.serve_forever()

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()