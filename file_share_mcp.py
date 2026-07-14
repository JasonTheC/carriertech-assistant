#!/usr/bin/env python3
"""
MCP server for sharing files as base64-encoded images or text content.
Tools: send_file (sends a file as base64 image or text), list_files (lists files in a directory)
"""

import json
import base64
import os
import uuid
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = 8910

TOOLS = [
    {
        "name": "send_file",
        "description": (
            "Send a file to the user via Discord. Queues the file for delivery; the Discord bot "
            "picks it up and posts it. For images (png, jpg, jpeg, gif, webp), creates a thumbnail "
            "if max_width is exceeded. Returns a short delivery confirmation, NOT the file contents. "
            "Use this to actually deliver screenshots, generated images, logs, or any file to the user."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Full path to the file to send"
                },
                "max_width": {
                    "type": "integer",
                    "description": "Max width for image thumbnails (default 1600)",
                    "default": 1600
                },
                "caption": {
                    "type": "string",
                    "description": "Optional caption/description for the file"
                }
            },
            "required": ["file_path"]
        }
    },
    {
        "name": "list_files",
        "description": (
            "List files in a directory with sizes. Useful for finding screenshots or other files to share."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "directory": {
                    "type": "string",
                    "description": "Directory path to list (default: /home/server)"
                },
                "pattern": {
                    "type": "string",
                    "description": "Optional filename pattern to filter (e.g. '*.png', 'screenshot*')"
                }
            },
            "required": []
        }
    }
]

IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp'}
MAX_INLINE_SIZE = 500_000  # ~500KB for inline images

# Queue dir watched by discord_agent_bot for outbound file delivery
QUEUE_DIR = Path(os.environ.get(
    "DISCORD_FILE_QUEUE_DIR",
    "/home/server/Desktop/Agent/.discord-outbox",
))
QUEUE_DIR.mkdir(parents=True, exist_ok=True)
# 25MB is Discord's normal upload cap for non-Nitro
DISCORD_MAX_UPLOAD = 25 * 1024 * 1024


def resize_image_if_needed(input_path: str, max_width: int = 1200) -> str:
    """If image is large, create a thumbnail. Returns path to use."""
    try:
        from PIL import Image
        img = Image.open(input_path)
        if img.width > max_width:
            ratio = max_width / img.width
            new_height = int(img.height * ratio)
            img = img.resize((max_width, new_height), Image.LANCZOS)
            # Save as JPEG for smaller size
            output_path = input_path.rsplit('.', 1)[0] + '_thumb.jpg'
            if 'RGB' not in img.mode:
                img = img.convert('RGB')
            img.save(output_path, 'JPEG', quality=85)
            return output_path
    except Exception:
        pass
    return input_path


class FileShareHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    sessions = {}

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
            self._rpc_error(400, -32600, "valid mcp-session-id required", None)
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
                    "serverInfo": {"name": "file-share-mcp", "version": "1.0.0"},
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
            
            if name == "send_file":
                self._handle_send_file(req_id, args)
            elif name == "list_files":
                self._handle_list_files(req_id, args)
            else:
                self._tool_response(req_id, f"Unknown tool: {name}", is_error=True)
            return

        self._rpc_error(400, -32601, f"Method not found: {method}", req_id)

    def _handle_send_file(self, req_id, args):
        file_path = args.get("file_path", "")
        max_width = args.get("max_width", 1600)
        caption = args.get("caption", "") or ""

        if not file_path or not os.path.exists(file_path):
            self._tool_response(req_id, f"File not found: {file_path}", is_error=True)
            return

        if os.path.isdir(file_path):
            self._tool_response(req_id, f"Path is a directory, not a file: {file_path}", is_error=True)
            return

        original_size = os.path.getsize(file_path)
        ext = os.path.splitext(file_path)[1].lower()
        path_to_send = file_path

        # Thumbnail large images so we stay under Discord's upload limit
        if ext in IMAGE_EXTENSIONS and original_size > MAX_INLINE_SIZE:
            try:
                path_to_send = resize_image_if_needed(file_path, max_width)
            except Exception as exc:
                self._tool_response(req_id, f"Image resize failed: {exc}", is_error=True)
                return

        send_size = os.path.getsize(path_to_send)
        if send_size > DISCORD_MAX_UPLOAD:
            self._tool_response(
                req_id,
                f"File too large for Discord upload: {send_size:,} bytes (limit {DISCORD_MAX_UPLOAD:,}). "
                f"Consider compressing or splitting.",
                is_error=True,
            )
            return

        # Atomic write: tmp then rename so the Discord bot never reads a half-written record
        record = {
            "id": uuid.uuid4().hex,
            "ts": time.time(),
            "file_path": str(path_to_send),
            "original_path": file_path,
            "original_size": original_size,
            "send_size": send_size,
            "caption": caption,
        }
        tmp = QUEUE_DIR / f".{record['id']}.json.tmp"
        final = QUEUE_DIR / f"{record['id']}.json"
        tmp.write_text(json.dumps(record))
        tmp.rename(final)

        filename = os.path.basename(path_to_send)
        msg = (
            f"queued for Discord delivery: {filename} ({send_size:,} bytes"
            + (f", resized from {original_size:,}" if path_to_send != file_path else "")
            + f"). delivery_id={record['id']}"
        )
        if caption:
            msg += f". caption={caption!r}"
        self._tool_response(req_id, msg)

    def _handle_list_files(self, req_id, args):
        directory = args.get("directory", "/home/server")
        pattern = args.get("pattern", "")
        
        if not os.path.isdir(directory):
            self._tool_response(req_id, f"Directory not found: {directory}", is_error=True)
            return
        
        try:
            import fnmatch
            files = []
            for item in sorted(os.listdir(directory)):
                full_path = os.path.join(directory, item)
                if pattern and not fnmatch.fnmatch(item, pattern):
                    continue
                try:
                    if os.path.isdir(full_path):
                        files.append(f"  📁 {item}/")
                    else:
                        size = os.path.getsize(full_path)
                        files.append(f"  📄 {item} ({size:,} bytes)")
                except Exception:
                    files.append(f"  ❓ {item} (error reading)")
            
            self._tool_response(req_id, f"📂 **{directory}**\n\n" + "\n".join(files))
        except Exception as e:
            self._tool_response(req_id, f"Error listing directory: {e}", is_error=True)

    def _tool_response(self, req_id, text, is_error=False):
        self._json({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": text}],
                "isError": is_error,
            },
        })

    def _json(self, payload):
        encoded = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _sse(self, payload, session_id=None):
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

    def _rpc_error(self, status, code, message, req_id):
        payload = {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}
        encoded = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _cors(self):
        origin = self.headers.get("Origin") or "*"
        req_h = self.headers.get("Access-Control-Request-Headers") or "accept, content-type, mcp-session-id"
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", req_h)
        self.send_header("Access-Control-Expose-Headers", "mcp-session-id, content-type")
        self.send_header("Vary", "Origin, Access-Control-Request-Headers")

    def log_message(self, format, *args):
        pass  # Suppress logs


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", PORT), FileShareHandler)
    print(f"File Share MCP server running on port {PORT}")
    server.serve_forever()
