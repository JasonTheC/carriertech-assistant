#!/usr/bin/env python3

from __future__ import annotations

import argparse
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Iterable
from urllib.parse import urlsplit


HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}


def build_cors_headers(origin: str | None, requested_headers: str | None) -> list[tuple[str, str]]:
    allow_origin = origin or "*"
    allow_headers = requested_headers or "accept, content-type, mcp-session-id, last-event-id"
    return [
        ("Access-Control-Allow-Origin", allow_origin),
        ("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS"),
        ("Access-Control-Allow-Headers", allow_headers),
        ("Access-Control-Expose-Headers", "mcp-session-id, content-type"),
        ("Vary", "Origin, Access-Control-Request-Headers"),
    ]


class MCPProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    upstream_scheme = "http"
    upstream_host = "127.0.0.1"
    upstream_port = 8903
    upstream_path = "/mcp"

    def do_OPTIONS(self) -> None:  # noqa: N802
        if self.path != self.upstream_path:
            self.send_error(404)
            return

        self.send_response(204)
        for header, value in build_cors_headers(
            self.headers.get("Origin"),
            self.headers.get("Access-Control-Request-Headers"),
        ):
            self.send_header(header, value)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        self._proxy_request()

    def do_POST(self) -> None:  # noqa: N802
        self._proxy_request()

    def do_DELETE(self) -> None:  # noqa: N802
        self._proxy_request()

    def _proxy_request(self) -> None:
        if self.path != self.upstream_path:
            self.send_error(404)
            return

        content_length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(content_length) if content_length else None

        timeout = None if self.command == "GET" else 300
        connection = http.client.HTTPConnection(self.upstream_host, self.upstream_port, timeout=timeout)
        try:
            connection.request(
                self.command,
                self.upstream_path,
                body=body,
                headers=self._forward_headers(),
            )
            upstream_response = connection.getresponse()
            status = upstream_response.status
            reason = upstream_response.reason

            # MCP spec §6.3: a server MUST return HTTP 404 when it does not
            # recognise the mcp-session-id.  Some backends (e.g. google-drive-mcp)
            # wrongly return 400 instead, which prevents the MCP SDK from
            # detecting the condition and re-initialising automatically.  Map any
            # 400 that arrives in response to a session-bearing request to 404 so
            # that the browser client triggers its "session expired → reconnect"
            # path rather than surfacing an opaque "Request timed out" error.
            has_session = bool(self.headers.get("mcp-session-id"))
            if status == 400 and has_session and self.command in ("POST", "DELETE"):
                status = 404
                reason = "Not Found (session not recognised)"

            self.send_response(status, reason)

            upstream_headers = self._response_headers(upstream_response.getheaders())
            ct = upstream_response.getheader("content-type", "")
            is_sse = "text/event-stream" in ct
            has_cl = upstream_response.getheader("content-length") is not None

            if not is_sse and not has_cl:
                # Non-SSE response with no declared body length.
                # The backend uses Transfer-Encoding: chunked which the proxy
                # strips as a hop-by-hop header.  Without either Content-Length
                # or Transfer-Encoding on the downstream response the client
                # cannot detect end-of-body and will block until the connection
                # closes (which may take several seconds due to keep-alive).
                # Buffer the (typically empty) body and add the correct header.
                buffered_body = upstream_response.read()
                for header, value in upstream_headers:
                    self.send_header(header, value)
                for header, value in build_cors_headers(
                    self.headers.get("Origin"),
                    self.headers.get("Access-Control-Request-Headers"),
                ):
                    self.send_header(header, value)
                self.send_header("Content-Length", str(len(buffered_body)))
                self.end_headers()
                if buffered_body:
                    self.wfile.write(buffered_body)
                    self.wfile.flush()
                return

            for header, value in upstream_headers:
                self.send_header(header, value)

            for header, value in build_cors_headers(
                self.headers.get("Origin"),
                self.headers.get("Access-Control-Request-Headers"),
            ):
                self.send_header(header, value)

            if not has_cl:
                # No Content-Length: the client must rely on connection close to
                # detect end-of-body.  Force close so end-of-writes = end-of-body.
                self.send_header("Connection", "close")
                self.close_connection = True

            self.end_headers()

            while True:
                chunk = upstream_response.read(64 * 1024)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except BrokenPipeError:
            return
        except OSError as exc:
            if self.wfile.closed:
                return
            self.send_error(502, explain=str(exc))
        finally:
            connection.close()

    def _forward_headers(self) -> dict[str, str]:
        forwarded: dict[str, str] = {}
        for header, value in self.headers.items():
            lower = header.lower()
            if lower in HOP_BY_HOP_HEADERS or lower == "host" or lower.startswith("access-control-"):
                continue
            forwarded[header] = value
        forwarded["Host"] = f"{self.upstream_host}:{self.upstream_port}"
        # Force connection close so the upstream signals EOF by closing the
        # TCP connection after each response.  Some servers (e.g. google-drive-mcp)
        # send Transfer-Encoding: chunked with Connection: keep-alive but never
        # emit the terminating zero-length chunk, which would cause read() to stall
        # for the full keep-alive timeout on every request.
        forwarded["Connection"] = "close"
        return forwarded

    def _response_headers(self, headers: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
        filtered: list[tuple[str, str]] = []
        for header, value in headers:
            lower = header.lower()
            if lower in HOP_BY_HOP_HEADERS or lower.startswith("access-control-"):
                continue
            filtered.append((header, value))
        return filtered

    def log_message(self, format: str, *args: object) -> None:
        return


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Add browser CORS headers in front of an MCP HTTP endpoint.")
    parser.add_argument("--listen-host", default="127.0.0.1")
    parser.add_argument("--listen-port", type=int, default=8901)
    parser.add_argument("--upstream", default="http://127.0.0.1:8903/mcp")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    upstream = urlsplit(args.upstream)
    if upstream.scheme != "http":
        raise SystemExit("Only http upstream URLs are supported")

    MCPProxyHandler.upstream_scheme = upstream.scheme
    MCPProxyHandler.upstream_host = upstream.hostname or "127.0.0.1"
    MCPProxyHandler.upstream_port = upstream.port or 80
    MCPProxyHandler.upstream_path = upstream.path or "/mcp"

    server = ThreadingHTTPServer((args.listen_host, args.listen_port), MCPProxyHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()