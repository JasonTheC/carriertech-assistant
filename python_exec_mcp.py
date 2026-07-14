#!/usr/bin/env python3
"""
MCP-compatible Python execution endpoint backed by a persistent, capable worker process.

The worker maintains a persistent namespace across all calls -- variables, imports,
and functions defined in one call are available in subsequent calls.  Full stdlib
and all installed third-party packages are available.  The agent workspace directory
is on sys.path so .py files written there can be imported immediately.
"""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


WORKER_PATH = Path(__file__).resolve().with_name("python_exec_worker.py")
DEFAULT_PORT = 8904
DEFAULT_WORKSPACE_DIR = Path(__file__).resolve().parent / "agent_workspace"
SESSION_TIMEOUT = 30 * 60   # 30 minutes
MAX_OUTPUT_CHARS = 24_000
DEFAULT_EXEC_TIMEOUT = 60
MAX_EXEC_TIMEOUT = 3600

log = logging.getLogger("python_exec_mcp")

TOOLS = [
    {
        "name": "execute_python",
        "description": (
            "Execute Python code in a persistent, fully capable environment. "
            "State (variables, imports, defined functions and classes) persists between "
            "calls -- each successive call continues from where the last left off. "
            "The full Python standard library and all installed third-party packages are "
            "available with no restrictions. You can perform file I/O, spawn subprocesses, "
            "install packages with pip (e.g. subprocess.run(['pip','install','pkg'],check=True)), "
            "and write .py modules to the workspace directory that can be imported in "
            "subsequent calls via normal import statements. "
            "Use this to build reusable utilities, process data, access system resources, "
            "and create persistent custom tools. "
            "The __workspace__ variable holds the path to the persistent workspace directory."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": (
                        "Python source code to execute. The value of the final expression "
                        "(if any) is captured and returned as the result, like a REPL."
                    ),
                },
                "timeout_secs": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_EXEC_TIMEOUT,
                    "default": DEFAULT_EXEC_TIMEOUT,
                    "description": (
                        f"Execution timeout in seconds (1-{MAX_EXEC_TIMEOUT}). "
                        f"Defaults to {DEFAULT_EXEC_TIMEOUT}. "
                        "Raise this for long-running tasks like package installs or "
                        "slow subprocesses. On timeout the session namespace is reset."
                    ),
                },
            },
            "required": ["code"],
        },
    },
    {
        "name": "render_pptx_slides",
        "description": (
            "Render slides of a .pptx file to preview images (a faithful layout/colour wireframe) so "
            "you can VISUALLY inspect them. Use this for any slide/deck/layout/readability task: after "
            "building or editing a deck, call this and actually LOOK at the returned images to verify "
            "no text runs off-page, no boxes overlap, and contrast is readable — do NOT rely on "
            "coordinate numbers alone. Returns one image per slide (up to 8) plus a text summary."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "pptx_path": {"type": "string", "description": "Path to the .pptx file."},
                "slides": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "Optional 1-based slide numbers to render. Omit to render all (capped at 8).",
                },
            },
            "required": ["pptx_path"],
        },
    },
]


class PersistentWorker:
    """Manages a single long-running Python worker subprocess shared across all sessions."""

    def __init__(self, workspace_dir: Path) -> None:
        self.workspace_dir = workspace_dir
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()

    def _start(self) -> None:
        """Start (or restart) the worker subprocess."""
        if self._proc is not None:
            try:
                self._proc.kill()
                self._proc.wait(timeout=2)
            except Exception:
                pass
            self._proc = None

        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self._proc = subprocess.Popen(
            [sys.executable, "-u", str(WORKER_PATH)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        # Initialise workspace (short timeout -- just IPC)
        result = self._send_receive(
            {"cmd": "set_workspace", "path": str(self.workspace_dir)},
            timeout=15,
        )
        if result is None:
            raise RuntimeError("Worker did not respond to set_workspace")

    def _is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _send_receive(self, msg: dict[str, Any], timeout: int) -> dict[str, Any] | None:
        """Send *msg* to the worker and wait up to *timeout* seconds for a response."""
        proc = self._proc
        if proc is None:
            return None

        result_holder: list[dict[str, Any] | None] = [None]
        exc_holder: list[str | None] = [None]

        def _io() -> None:
            try:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                result_holder[0] = (
                    json.loads(line)
                    if line.strip()
                    else {"ok": False, "error": "worker closed stdout unexpectedly"}
                )
            except Exception as exc:  # noqa: BLE001
                exc_holder[0] = str(exc)

        t = threading.Thread(target=_io, daemon=True)
        t.start()
        t.join(timeout=timeout)

        if t.is_alive():
            return None  # timed out

        if exc_holder[0]:
            return {"ok": False, "error": exc_holder[0]}

        return result_holder[0]

    def execute(self, code: str, timeout: int) -> dict[str, Any]:
        """Execute *code* in the persistent worker.  Thread-safe."""
        with self._lock:
            if not self._is_alive():
                try:
                    self._start()
                    log.info("Python worker (re)started, workspace: %s", self.workspace_dir)
                except Exception as exc:
                    return {"ok": False, "error": f"Failed to start worker: {exc}",
                            "traceback": "", "stdout": "", "stderr": ""}

            result = self._send_receive({"cmd": "execute", "code": code}, timeout=timeout)

            if result is None:
                # Timeout -- kill worker so next call gets a fresh one
                try:
                    assert self._proc is not None
                    self._proc.kill()
                    self._proc.wait(timeout=2)
                except Exception:
                    pass
                self._proc = None
                return {
                    "ok": False,
                    "error": (
                        f"Execution timed out after {timeout}s. "
                        "The session namespace has been reset. "
                        "Increase timeout_secs if the task needs more time."
                    ),
                    "traceback": "",
                    "stdout": "",
                    "stderr": "",
                }

            return result

    def shutdown(self) -> None:
        with self._lock:
            if self._proc is not None:
                try:
                    self._send_receive({"cmd": "shutdown"}, timeout=5)
                    self._proc.wait(timeout=5)
                except Exception:
                    pass
                try:
                    self._proc.kill()
                except Exception:
                    pass
                self._proc = None


# Global worker -- initialised in main()
_worker: PersistentWorker | None = None


def _trim(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + "\n...[output truncated]"


class PythonExecMCPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    sessions: dict[str, float] = {}

    # ── HTTP verbs ────────────────────────────────────────────────────────────

    def do_OPTIONS(self) -> None:  # noqa: N802
        if self.path != "/mcp":
            self.send_error(404)
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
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
        if not sid or sid not in self.sessions:
            self._rpc_error(400, -32600, "valid mcp-session-id required", None)
            return
        self.sessions.pop(sid, None)
        self.send_response(200)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/mcp":
            self.send_error(404)
            return
        self._purge_sessions()

        try:
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            req = json.loads(body.decode("utf-8"))
        except Exception:  # noqa: BLE001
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
                        "capabilities": {"resources": {}, "tools": {}},
                        "serverInfo": {"name": "python-exec-mcp", "version": "0.2.0"},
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
            self._json({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
            return

        if method == "tools/call":
            params = req.get("params") or {}
            name = params.get("name")
            args = params.get("arguments") or {}
            if name == "execute_python":
                self._do_execute(req_id, args)
                return
            if name == "render_pptx_slides":
                self._do_render_pptx(req_id, args)
                return
            self._json({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: unknown tool: {name}"}],
                    "isError": True,
                },
            })
            return

        self._rpc_error(400, -32601, f"Method not found: {method}", req_id)

    # ── Tool handler ──────────────────────────────────────────────────────────

    def _do_execute(self, req_id: Any, args: dict[str, Any]) -> None:
        global _worker
        if _worker is None:
            self._tool_error(req_id, "Python worker not initialized")
            return

        code = str(args.get("code", ""))
        if not code.strip():
            self._tool_error(req_id, "code must not be empty")
            return

        try:
            timeout = max(1, min(int(args.get("timeout_secs", DEFAULT_EXEC_TIMEOUT)), MAX_EXEC_TIMEOUT))
        except (TypeError, ValueError):
            timeout = DEFAULT_EXEC_TIMEOUT

        result = _worker.execute(code, timeout)

        if not result.get("ok"):
            parts = [f"Error: {result.get('error', 'Execution failed')}"]
            if result.get("traceback", "").strip():
                parts.append(f"Traceback:\n{result['traceback'].strip()}")
            if result.get("stdout", "").strip():
                parts.append(f"Stdout:\n{result['stdout'].rstrip()}")
            if result.get("stderr", "").strip():
                parts.append(f"Stderr:\n{result['stderr'].rstrip()}")
            self._tool_error(req_id, _trim("\n\n".join(parts)), is_error=True)
            return

        out_parts: list[str] = []
        if result.get("stdout"):
            out_parts.append(f"Stdout:\n{result['stdout'].rstrip()}")
        if result.get("stderr"):
            out_parts.append(f"Stderr:\n{result['stderr'].rstrip()}")
        if result.get("result_repr") is not None:
            out_parts.append(f"Result:\n{result['result_repr']}")
        if not out_parts:
            out_parts.append("Execution completed with no output.")

        self._json({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": _trim("\n\n".join(out_parts))}],
                "isError": False,
            },
        })

    # ── Slide rendering (visual QA) ──────────────────────────────────────────

    def _do_render_pptx(self, req_id: Any, args: dict[str, Any]) -> None:
        import base64 as _b64
        from pathlib import Path as _P

        pptx_path = str(args.get("pptx_path", "")).strip()
        if not pptx_path:
            self._tool_error(req_id, "pptx_path is required")
            return
        if not _P(pptx_path).exists():
            self._tool_error(req_id, f"file not found: {pptx_path}", is_error=True)
            return
        try:
            from pptx import Presentation

            prs = Presentation(pptx_path)
        except Exception as exc:
            self._tool_error(req_id, f"failed to open pptx: {type(exc).__name__}: {exc}", is_error=True)
            return

        wanted = args.get("slides")
        total = len(prs.slides)
        if isinstance(wanted, list) and wanted:
            idxs = [i for i in wanted if isinstance(i, int) and 1 <= i <= total]
        else:
            idxs = list(range(1, min(total, 8) + 1))
        if not idxs:
            self._tool_error(req_id, f"no slides to render (deck has {total})", is_error=True)
            return

        content: list[dict[str, Any]] = [{
            "type": "text",
            "text": (
                f"Rendered {len(idxs)} of {total} slide(s) from {pptx_path}. Inspect each image for "
                "off-page text, overlaps, and readable contrast before declaring the layout fixed."
            ),
        }]
        for n in idxs:
            png = self._render_slide_png(prs, n - 1)
            if png is None:
                content.append({"type": "text", "text": f"(slide {n}: render failed)"})
                continue
            content.append({
                "type": "image",
                "data": _b64.b64encode(png).decode("ascii"),
                "mimeType": "image/png",
            })
        self._json({"jsonrpc": "2.0", "id": req_id, "result": {"content": content, "isError": False}})

    def _render_slide_png(self, prs: Any, slide_index: int) -> bytes | None:
        try:
            import io
            from PIL import Image, ImageDraw, ImageFont
            from pptx.enum.dml import MSO_FILL
        except Exception:
            return None
        try:
            slide = list(prs.slides)[slide_index]
            sw, sh = prs.slide_width, prs.slide_height
            render_w = 960
            scale = render_w / float(sw or 1)
            render_h = int((sh or 1) * scale)
            img = Image.new("RGB", (render_w, render_h), "white")
            draw = ImageDraw.Draw(img)
            try:
                font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 14)
            except Exception:
                font = ImageFont.load_default()

            def emu_to_px(v: Any) -> int:
                return int((v or 0) * scale)

            def color_rgb(color_obj: Any, default):
                try:
                    hexs = str(color_obj.rgb)
                    return tuple(int(hexs[i:i + 2], 16) for i in (0, 2, 4))
                except Exception:
                    return default

            for shape in slide.shapes:
                try:
                    l, t = emu_to_px(shape.left), emu_to_px(shape.top)
                    w, h = emu_to_px(shape.width), emu_to_px(shape.height)
                except Exception:
                    continue
                fill = None
                try:
                    if shape.fill.type == MSO_FILL.SOLID:
                        fill = color_rgb(shape.fill.fore_color, None)
                except Exception:
                    fill = None
                if w > 0 and h > 0:
                    draw.rectangle([l, t, l + w, t + h], fill=fill, outline=(170, 170, 170))
                try:
                    if shape.has_text_frame:
                        txt = shape.text_frame.text.strip()
                        if txt:
                            tcolor = (17, 17, 17)
                            for para in shape.text_frame.paragraphs:
                                for run in para.runs:
                                    c = color_rgb(run.font.color, None)
                                    if c:
                                        tcolor = c
                                        break
                                if any(color_rgb(r.font.color, None) for r in para.runs):
                                    break
                            snippet = txt.replace("\n", " | ")
                            if len(snippet) > 90:
                                snippet = snippet[:87] + "..."
                            draw.text((l + 4, t + 3), snippet, fill=tcolor, font=font)
                except Exception:
                    pass
            bio = io.BytesIO()
            img.save(bio, format="PNG")
            return bio.getvalue()
        except Exception:
            return None

    # ── Response helpers ──────────────────────────────────────────────────────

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


# ── CLI ────────────────────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="MCP-compatible Python execution endpoint with persistent namespace."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--workspace-dir",
        default=str(DEFAULT_WORKSPACE_DIR),
        help="Persistent directory for agent-written files (default: agent_workspace/)",
    )
    return parser.parse_args()


def main() -> None:
    global _worker
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = parse_args()

    workspace = Path(args.workspace_dir).resolve()
    workspace.mkdir(parents=True, exist_ok=True)

    _worker = PersistentWorker(workspace)
    try:
        _worker._start()  # noqa: SLF001
        log.info("Python worker started, workspace: %s", workspace)
    except Exception as exc:
        log.warning("Failed to pre-start Python worker (will retry on first call): %s", exc)

    server = ThreadingHTTPServer((args.host, args.port), PythonExecMCPHandler)
    log.info("Python Exec MCP listening on %s:%d", args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if _worker:
            _worker.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
