#!/usr/bin/env python3
"""
Long-running Python execution worker with persistent namespace.

Messages are newline-delimited JSON on stdin/stdout.

  {"cmd": "set_workspace", "path": "/abs/path"}
    -> {"ok": true}

  {"cmd": "execute", "code": "...python source..."}
    -> {"ok": true, "stdout": "...", "stderr": "...", "result_repr": "..."|null}
    -> {"ok": false, "error": "...", "traceback": "...", "stdout": "...", "stderr": "..."}

  {"cmd": "shutdown"}  ->  (process exits)

Full stdlib and all installed packages are available. No sandbox restrictions.
"""

from __future__ import annotations

import ast
import contextlib
import importlib
import io
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any


class _FdRedirect:
    """Context manager that redirects a raw file descriptor to an os.pipe buffer.

    This captures output written directly to the OS-level fd (e.g. by subprocesses
    spawned with default stdout inheritance) so it never contaminates the JSON pipe.
    After the ``with`` block exits, the captured bytes are available via ``.captured``.
    """

    def __init__(self, fd: int) -> None:
        self._fd = fd
        self._saved: int | None = None
        self._read_end: int | None = None
        self.captured: str = ""

    def __enter__(self) -> "_FdRedirect":
        self._saved = os.dup(self._fd)
        r, w = os.pipe()
        self._read_end = r
        os.set_inheritable(r, False)
        os.set_blocking(r, False)
        os.dup2(w, self._fd)
        os.close(w)
        return self

    def __exit__(self, *_: object) -> None:
        # Restore the original fd before draining so writers are unblocked
        os.dup2(self._saved, self._fd)  # type: ignore[arg-type]
        os.close(self._saved)  # type: ignore[arg-type]
        # Drain whatever subprocesses wrote into the pipe
        chunks: list[bytes] = []
        while True:
            try:
                chunk = os.read(self._read_end, 65536)  # type: ignore[arg-type]
                if not chunk:
                    break
                chunks.append(chunk)
            except BlockingIOError:
                break
        os.close(self._read_end)  # type: ignore[arg-type]
        self.captured = b"".join(chunks).decode("utf-8", errors="replace")


def _run_code(code: str, namespace: dict[str, Any]) -> dict[str, Any]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    result_repr: str | None = None

    fd1_redirect = _FdRedirect(1)
    fd2_redirect = _FdRedirect(2)

    try:
        with fd1_redirect, fd2_redirect, \
             contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            tree = ast.parse(code, mode="exec")
            # Capture value of the last expression (REPL-style)
            if tree.body and isinstance(tree.body[-1], ast.Expr):
                exec_stmts = tree.body[:-1]
                if exec_stmts:
                    mod = ast.Module(body=exec_stmts, type_ignores=[])
                    ast.fix_missing_locations(mod)
                    exec(compile(mod, "<input>", "exec"), namespace)
                expr = ast.Expression(body=tree.body[-1].value)
                ast.fix_missing_locations(expr)
                value = eval(compile(expr, "<input>", "eval"), namespace)
                if value is not None:
                    result_repr = repr(value)
            else:
                exec(compile(tree, "<input>", "exec"), namespace)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": str(exc),
            "traceback": traceback.format_exc(),
            "stdout": stdout_buf.getvalue() + fd1_redirect.captured,
            "stderr": stderr_buf.getvalue() + fd2_redirect.captured,
        }

    # Drain anything subprocesses wrote directly to fd 1/2
    # Invalidate import caches so newly written .py files are importable immediately
    importlib.invalidate_caches()

    return {
        "ok": True,
        "stdout": stdout_buf.getvalue() + fd1_redirect.captured,
        "stderr": stderr_buf.getvalue() + fd2_redirect.captured,
        "result_repr": result_repr,
    }


def main() -> None:
    namespace: dict[str, Any] = {}

    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue

        try:
            msg = json.loads(raw)
        except json.JSONDecodeError as exc:
            sys.stdout.write(json.dumps({"ok": False, "error": f"JSON parse error: {exc}"}) + "\n")
            sys.stdout.flush()
            continue

        cmd = msg.get("cmd")

        if cmd == "set_workspace":
            workspace = str(msg.get("path", "")).strip()
            if workspace:
                Path(workspace).mkdir(parents=True, exist_ok=True)
                os.chdir(workspace)
                if workspace not in sys.path:
                    sys.path.insert(0, workspace)
                namespace["__workspace__"] = workspace
            sys.stdout.write(json.dumps({"ok": True}) + "\n")
            sys.stdout.flush()

        elif cmd == "execute":
            code = str(msg.get("code", ""))
            if not code.strip():
                sys.stdout.write(json.dumps({"ok": False, "error": "code must not be empty"}) + "\n")
                sys.stdout.flush()
                continue
            result = _run_code(code, namespace)
            sys.stdout.write(json.dumps(result) + "\n")
            sys.stdout.flush()

        elif cmd == "shutdown":
            break

        else:
            sys.stdout.write(json.dumps({"ok": False, "error": f"unknown command: {cmd}"}) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
