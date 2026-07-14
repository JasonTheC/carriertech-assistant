#!/usr/bin/env python3
"""
MCP server for reading file contents — PDFs, DOCX, images (OCR), TXT, etc.
Tools: read_file (extract text from any supported file), ocr_image (read text from images/screenshots)
"""

import json
import os
import uuid
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = 8911

# Install deps on first run
import subprocess, sys
for pkg in ["pypdf", "python-docx", "Pillow", "pytesseract", "mammoth"]:
    try:
        __import__(pkg.replace("-", "_"))
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "--break-system-packages", pkg], check=True, capture_output=True)

from pypdf import PdfReader
import docx
import mammoth
from PIL import Image
import pytesseract

TOOLS = [
    {
        "name": "read_file",
        "description": (
            "Extract text content from a file on this server. Supports: .txt, .pdf, .docx, .csv, .json, .md, .xml, .html"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Absolute path to the file"},
                "max_chars": {"type": "integer", "description": "Max characters to return (default 50000)", "default": 50000}
            },
            "required": ["file_path"]
        }
    },
    {
        "name": "ocr_image",
        "description": (
            "Extract text from an image using OCR (Tesseract). Use for screenshots of emails, documents, chats, etc."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_path": {"type": "string", "description": "Absolute path to the image file (.png, .jpg, .jpeg, .tiff, .bmp)"}
            },
            "required": ["image_path"]
        }
    }
]


def read_file_content(file_path: str, max_chars: int = 50000) -> str:
    if not os.path.exists(file_path):
        return f"File not found: {file_path}"
    
    ext = Path(file_path).suffix.lower()
    size = os.path.getsize(file_path)
    
    try:
        if ext == ".txt":
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        elif ext == ".pdf":
            reader = PdfReader(file_path)
            text = "\n\n".join([p.extract_text() or "" for p in reader.pages])
        elif ext in [".docx", ".doc"]:
            try:
                doc = docx.Document(file_path)
                text = "\n".join([p.text for p in doc.paragraphs if p.text.strip()])
            except Exception:
                with open(file_path, "rb") as f:
                    result = mammoth.convert_to_markdown(f)
                    text = result.value
        elif ext in [".json", ".xml", ".html", ".md", ".csv"]:
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        else:
            return f"Unsupported type: {ext}. Use ocr_image for images. Supported: .txt, .pdf, .docx, .csv, .json, .md, .xml, .html"
        
        if len(text) > max_chars:
            text = text[:max_chars] + "\n\n[TRUNCATED]"
        
        return f"File: {os.path.basename(file_path)}\nType: {ext}\nSize: {size:,} bytes\n\n--- CONTENT ---\n{text}"
    except Exception as e:
        return f"Error reading {file_path}: {str(e)}"


def ocr_image_content(image_path: str) -> str:
    if not os.path.exists(image_path):
        return f"Image not found: {image_path}"
    
    try:
        with Image.open(image_path) as img:
            img = img.convert("L")
            text = pytesseract.image_to_string(img)
        
        if not text.strip():
            return f"Image: {os.path.basename(image_path)}\nNo text detected via OCR."
        
        return f"Image: {os.path.basename(image_path)}\n--- OCR TEXT ---\n{text}"
    except Exception as e:
        return f"Error processing image {image_path}: {str(e)}"


class FileReaderHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    sessions = {}

    def log_message(self, format, *args):
        pass  # suppress logs

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, mcp-session-id")

    def _sse(self, data, session_id=None):
        body = json.dumps(data).encode("utf-8")
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "application/json")
        if session_id:
            self.send_header("mcp-session-id", session_id)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _rpc_error(self, status, code, message, req_id):
        body = json.dumps({"jsonrpc": "2.0", "error": {"code": code, "message": message}, "id": req_id}).encode()
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        if self.path != "/mcp":
            self.send_error(404)
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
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

    def do_DELETE(self):
        if self.path != "/mcp":
            self.send_error(404)
            return
        sid = self.headers.get("mcp-session-id")
        if not sid or sid not in self.sessions:
            self._rpc_error(400, -32600, "valid session required", None)
            return
        self.sessions.pop(sid, None)
        self.send_response(200)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        if self.path != "/mcp":
            self.send_error(404)
            return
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
                    "serverInfo": {"name": "file-reader-mcp", "version": "1.0.0"},
                },
            }, session_id=sid)
            return

        sid = self.headers.get("mcp-session-id")
        if not sid or sid not in self.sessions:
            self._rpc_error(400, -32600, "expected initialize or valid session", req_id)
            return

        self.sessions[sid] = time.time()

        if method == "tools/list":
            self._sse({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
            return

        if method == "tools/call":
            params = req.get("params", {})
            tool_name = params.get("name")
            args = params.get("arguments", {})

            if tool_name == "read_file":
                result = read_file_content(**args)
            elif tool_name == "ocr_image":
                result = ocr_image_content(**args)
            else:
                self._rpc_error(400, -32601, f"Unknown tool: {tool_name}", req_id)
                return

            self._sse({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": result}]}})
            return

        self._rpc_error(400, -32601, f"Unknown method: {method}", req_id)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", PORT), FileReaderHandler)
    print(f"File reader MCP server running on port {PORT}")
    server.serve_forever()
