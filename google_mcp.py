#!/usr/bin/env python3
"""MCP server for Gmail drafts and Google Calendar reminders.

Tools:
  create_gmail_draft   – Create a draft email (to, subject, body)
  list_gmail_messages  – List recent inbox messages
  search_gmail         – Search messages by Gmail query (e.g. bounce-backs)
  read_gmail_message   – Read a single message's full content by ID
  list_gmail_drafts    – List recent draft emails
  delete_gmail_draft   – Delete a draft by ID
  create_calendar_event – Create a calendar event / reminder
  list_calendar_events  – List upcoming calendar events
  search_calendar       – Search calendar events by keyword

Auth: OAuth2 user credentials. Place a downloaded Google Cloud "OAuth Client ID
(JSON)" file as GOOGLE_CREDENTIALS_PATH (env var or --credentials flag).
The first call will open a browser for consent; subsequent calls reuse the
cached token file."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

try:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
except ImportError as exc:
    print(
        f"Missing Google API packages: {exc}\n"
        "Install them with: pip install google-api-python-client google-auth-oauthlib",
        file=sys.stderr,
    )
    sys.exit(1)


DEFAULT_PORT = 8907
SCOPES = [
    "https://www.googleapis.com/auth/drafts",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.events",
]
SESSION_TIMEOUT = 30 * 60
MAX_RESULT_CHARS = 16_000

log = logging.getLogger("google_mcp")


def _load_credentials(credentials_path: str | None, token_path: str):
    """Load cached token or perform OAuth2 flow. Returns valid Credentials."""
    tp = Path(token_path)
    if tp.exists():
        try:
            raw = json.loads(tp.read_text())
            scopes = raw.get("scopes", SCOPES)
            creds = Credentials(
                token=raw["token"],
                refresh_token=raw.get("refresh_token"),
                token_uri=raw.get("token_uri", "https://oauth2.googleapis.com/token"),
                client_id=raw.get("client_id"),
                client_secret=raw.get("client_secret"),
                scopes=scopes,
            )
            if not creds.valid and creds.refresh_token:
                creds.refresh(Request())
            log.info("Loaded cached Google token from %s", token_path)
            return creds
        except Exception as exc:
            log.warning("Cached token unusable (%s), re-authing", exc)

    # Need fresh auth – read the JSON client secrets
    cp = credentials_path or os.environ.get("GOOGLE_CREDENTIALS_PATH")
    if not cp or not Path(cp).exists():
        raise RuntimeError(
            f"No Google OAuth credentials found. "
            f"Download 'OAuth Client ID (JSON)' from Google Cloud Console and set GOOGLE_CREDENTIALS_PATH={cp or '(unset)'}. "
            f"Or pass --credentials /path/to/file.json to this server."
        )
    flow = InstalledAppFlow.from_client_secrets_file(str(cp), SCOPES)
    creds = flow.run_local_server(port=0)
    with open(str(tp), "w", encoding="utf-8") as fh:
        fh.write(creds.to_json())
    return creds


def _build_services(credentials):
    gmail = build("gmail", "v1", credentials=credentials, cache_discovery=False)
    calendar = build("calendar", "v3", credentials=credentials, cache_discovery=False)
    return gmail, calendar


class GoogleState:
    def __init__(self, credentials_path: str | None, token_path: str):
        self.credentials_path = credentials_path
        self.token_path = token_path
        self.gmail = None
        self.calendar = None
        self._lock = threading.Lock()

    def ensure(self):
        if self.gmail is not None:
            return
        with self._lock:
            if self.gmail is not None:
                return
            creds = _load_credentials(self.credentials_path, self.token_path)
            self.gmail, self.calendar = _build_services(creds)
            log.info("Google services initialized (token: %s)", self.token_path)


TOOLS = [
    {
        "name": "create_gmail_draft",
        "description": (
            "Create a Gmail draft. The email will NOT be sent – it appears in the "
            "user's Gmail drafts folder for review."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "to": {
                    "type": "string",
                    "description": "Recipient email address (comma-separated for multiple).",
                },
                "subject": {"type": "string", "description": "Email subject line."},
                "body": {
                    "type": "string",
                    "description": "Email body text. Plain text or HTML.",
                },
                "from": {
                    "type": "string",
                    "description": "Optional 'From' address / alias to send as.",
                },
            },
            "required": ["to", "subject", "body"],
        },
    },
    {
        "name": "list_gmail_messages",
        "description": (
            "List recent Gmail inbox messages (sender, subject, snippet, ID). "
            "Use read_gmail_message with an ID to get the full body."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_results": {
                    "type": "integer",
                    "default": 20,
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Number of messages to return.",
                },
                "label": {
                    "type": "string",
                    "description": "Optional Gmail label/folder to list (e.g. INBOX, SPAM). Defaults to INBOX.",
                },
            },
        },
    },
    {
        "name": "search_gmail",
        "description": (
            "Search Gmail messages with a Gmail search query. Examples: "
            "'from:mailer-daemon' or 'subject:(Address not found)' to find bounce-backs, "
            "'is:unread', 'newer_than:2d'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Gmail search query string.",
                },
                "max_results": {
                    "type": "integer",
                    "default": 20,
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Number of messages to return.",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "read_gmail_message",
        "description": "Read the full content (headers + body) of a single Gmail message by its ID.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message_id": {
                    "type": "string",
                    "description": "The message ID (from list_gmail_messages or search_gmail).",
                },
            },
            "required": ["message_id"],
        },
    },
    {
        "name": "list_gmail_drafts",
        "description": "List recent Gmail drafts. Returns up to 20 by default.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_results": {
                    "type": "integer",
                    "default": 20,
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Number of drafts to return.",
                },
            },
        },
    },
    {
        "name": "delete_gmail_draft",
        "description": "Delete a Gmail draft by its ID.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "draft_id": {
                    "type": "string",
                    "description": "The draft ID (from list_gmail_drafts).",
                },
            },
            "required": ["draft_id"],
        },
    },
    {
        "name": "create_calendar_event",
        "description": (
            "Create a Google Calendar event or reminder. Use this for scheduling "
            "meetings, reminders, deadlines, etc."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "summary": {
                    "type": "string",
                    "description": "Event title / summary.",
                },
                "description": {
                    "type": "string",
                    "description": "Optional description / notes.",
                },
                "start_time": {
                    "type": "string",
                    "description": (
                        "Start time in ISO 8601 format, e.g. '2026-06-20T09:00:00+01:00'. "
                        "If only a date is given ('2026-06-20') it becomes an all-day event."
                    ),
                },
                "end_time": {
                    "type": "string",
                    "description": (
                        "End time in ISO 8601. If omitted, defaults to start + 30 minutes "
                        "(or end of day for all-day events)."
                    ),
                },
                "attendees": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of email addresses to invite.",
                },
                "location": {
                    "type": "string",
                    "description": "Event location.",
                },
                "reminder_minutes": {
                    "type": "integer",
                    "default": 10,
                    "description": "Pop-up reminder N minutes before the event.",
                },
            },
            "required": ["summary", "start_time"],
        },
    },
    {
        "name": "list_calendar_events",
        "description": "List upcoming Google Calendar events.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "days_ahead": {
                    "type": "integer",
                    "default": 7,
                    "minimum": 1,
                    "maximum": 90,
                    "description": "How many days ahead to list (default 7).",
                },
                "max_results": {
                    "type": "integer",
                    "default": 25,
                    "minimum": 1,
                    "maximum": 250,
                    "description": "Max events to return.",
                },
            },
        },
    },
    {
        "name": "search_calendar",
        "description": "Search calendar events by keyword in title or description.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search keyword.",
                },
                "days_ahead": {
                    "type": "integer",
                    "default": 30,
                    "minimum": 1,
                    "maximum": 365,
                    "description": "Look-ahead window in days.",
                },
            },
            "required": ["query"],
        },
    },
]


def _build_mime_message(to, subject, body, from_addr=None, cc=None, bcc=None):
    import email
    import base64

    msg = email.message.EmailMessage()
    msg["To"] = to
    msg["Subject"] = subject
    if from_addr:
        msg["From"] = from_addr
    if cc:
        msg["Cc"] = cc
    if bcc:
        msg["Bcc"] = bcc
    # Detect HTML
    if body.strip().startswith("<"):
        msg.set_content(body, subtype="html")
    else:
        msg.set_content(body)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8").rstrip("=")
    return raw


def _headers_dict(payload):
    return {h["name"].lower(): h["value"] for h in (payload or {}).get("headers", [])}


def _extract_message_body(payload):
    """Walk a Gmail message payload and return the best-effort plain-text body."""
    import base64

    def decode(data):
        if not data:
            return ""
        return base64.urlsafe_b64decode(data.encode("utf-8")).decode("utf-8", errors="replace")

    if not payload:
        return ""
    mime = payload.get("mimeType", "")
    body_data = payload.get("body", {}).get("data")
    if mime == "text/plain" and body_data:
        return decode(body_data)
    parts = payload.get("parts") or []
    # Prefer text/plain, fall back to text/html, then recurse into multipart parts.
    for want in ("text/plain", "text/html"):
        for part in parts:
            if part.get("mimeType") == want and part.get("body", {}).get("data"):
                return decode(part["body"]["data"])
    for part in parts:
        nested = _extract_message_body(part)
        if nested:
            return nested
    if body_data:
        return decode(body_data)
    return ""


class GoogleMCPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    sessions: dict[str, float] = {}
    state: GoogleState | None = None

    def do_OPTIONS(self) -> None:  # noqa: N802
        if self.path != "/mcp":
            self.send_error(404)
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._json(200, {"ok": True, "server": "google-mcp"})
            return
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
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "google-mcp", "version": "0.1.0"},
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
            self._json(200, {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
            return

        if method == "tools/call":
            params = req.get("params") or {}
            name = params.get("name")
            args = params.get("arguments") or {}
            handler_name = f"_tool_{name.replace('-', '_')}"
            handler = getattr(self, handler_name, None)
            if handler is None:
                self._tool_result(req_id, f"Error: unknown tool: {name}", error=True)
                return
            try:
                result_text = handler(args)
                self._tool_result(req_id, result_text)
            except Exception as exc:
                log.exception("Tool %s failed", name)
                self._tool_result(req_id, f"[error] {exc}", error=True)
            return

        self._rpc_error(400, -32601, f"Method not found: {method}", req_id)

    # ── Tool handlers ────────────────────────────────────────────────────────

    def _tool_create_gmail_draft(self, args):
        state = GoogleMCPHandler.state
        assert state is not None
        state.ensure()

        to = str(args["to"])
        subject = str(args["subject"])
        body = str(args["body"])
        from_addr = args.get("from")

        raw = _build_mime_message(to, subject, body, from_addr=from_addr)
        draft = state.gmail.users().drafts().create(
            userId="me", body={"message": {"raw": raw}}
        ).execute()
        did = draft.get("id", "unknown")
        return f"Gmail draft created (ID: {did}). To: {to} | Subject: {subject}"

    def _list_messages(self, *, query=None, label_ids=None, max_results=20):
        state = GoogleMCPHandler.state
        assert state is not None
        state.ensure()

        max_results = min(int(max_results), 100)
        list_kwargs = {"userId": "me", "maxResults": max_results}
        if query:
            list_kwargs["q"] = query
        if label_ids:
            list_kwargs["labelIds"] = label_ids
        res = state.gmail.users().messages().list(**list_kwargs).execute()
        ids = res.get("messages", [])
        if not ids:
            return None, "No messages found."

        lines = []
        for m in ids[:max_results]:
            mid = m.get("id", "?")
            full = state.gmail.users().messages().get(
                userId="me", id=mid, format="metadata",
                metadataHeaders=["From", "To", "Subject", "Date"],
            ).execute()
            headers = _headers_dict(full.get("payload"))
            snippet = full.get("snippet", "")[:140]
            lines.append(
                f"ID: {mid} | Date: {headers.get('date','?')} | From: {headers.get('from','?')} "
                f"| Subject: {headers.get('subject','(none)')} | {snippet}"
            )
        return lines, None

    def _tool_list_gmail_messages(self, args):
        label = str(args.get("label", "INBOX")).upper() or "INBOX"
        lines, empty = self._list_messages(label_ids=[label], max_results=args.get("max_results", 20))
        if empty:
            return empty
        return _trim(f"{len(lines)} message(s) in {label}:\n" + "\n".join(lines))

    def _tool_search_gmail(self, args):
        query = str(args["query"])
        lines, empty = self._list_messages(query=query, max_results=args.get("max_results", 20))
        if empty:
            return f"No messages match: {query}"
        return _trim(f"{len(lines)} message(s) matching '{query}':\n" + "\n".join(lines))

    def _tool_read_gmail_message(self, args):
        state = GoogleMCPHandler.state
        assert state is not None
        state.ensure()

        mid = str(args["message_id"])
        full = state.gmail.users().messages().get(userId="me", id=mid, format="full").execute()
        payload = full.get("payload", {})
        headers = _headers_dict(payload)
        body = _extract_message_body(payload) or full.get("snippet", "")
        out = (
            f"From: {headers.get('from','?')}\n"
            f"To: {headers.get('to','?')}\n"
            f"Date: {headers.get('date','?')}\n"
            f"Subject: {headers.get('subject','(none)')}\n\n"
            f"{body}"
        )
        return _trim(out)

    def _tool_list_gmail_drafts(self, args):
        state = GoogleMCPHandler.state
        assert state is not None
        state.ensure()

        max_results = min(int(args.get("max_results", 20)), 100)
        res = state.gmail.users().drafts().list(userId="me", maxResults=max_results).execute()
        drafts = res.get("messages", [])
        if not drafts:
            return "No drafts found."

        lines = []
        for d in drafts[:max_results]:
            did = d.get("id", "?")
            full = state.gmail.users().drafts().get(userId="me", id=did, format="full").execute()
            msg = full.get("message", {})
            headers = {}
            for h in msg.get("payload", {}).get("headers", []):
                headers[h["name"].lower()] = h["value"]
            snippet = msg.get("snippet", "")[:120]
            lines.append(f"ID: {did} | From: {headers.get('from','?')} | To: {headers.get('to','?')} | Subject: {headers.get('subject','(none)')} | {snippet}")

        result = f"{len(lines)} draft(s):\n" + "\n".join(lines)
        return _trim(result)

    def _tool_delete_gmail_draft(self, args):
        state = GoogleMCPHandler.state
        assert state is not None
        state.ensure()

        draft_id = str(args["draft_id"])
        state.gmail.users().drafts().delete(userId="me", id=draft_id).execute()
        return f"Gmail draft deleted (ID: {draft_id})"

    def _tool_create_calendar_event(self, args):
        state = GoogleMCPHandler.state
        assert state is not None
        state.ensure()

        summary = str(args["summary"])
        start_time = str(args["start_time"])
        description = args.get("description") or ""
        end_time = args.get("end_time")
        attendees = args.get("attendees") or []
        location = args.get("location")
        reminder_mins = int(args.get("reminder_minutes", 10))

        # Determine if all-day event
        is_all_day = len(start_time) == 10  # "YYYY-MM-DD" only

        event_body = {"summary": summary}
        if description:
            event_body["description"] = description
        if location:
            event_body["location"] = location

        if is_all_day:
            event_body["start"] = {"date": start_time, "timeZone": "Europe/London"}
            if end_time and len(end_time) == 10:
                event_body["end"] = {"date": end_time, "timeZone": "Europe/London"}
            else:
                event_body["end"] = {"date": start_time, "timeZone": "Europe/London"}
        else:
            try:
                dt_start = datetime.fromisoformat(start_time)
            except ValueError:
                raise RuntimeError(f"Invalid ISO 8601 start_time: {start_time}") from None

            tz = dt_start.tzinfo.isoformat() if dt_start.tzinfo else "Europe/London"
            event_body["start"] = {
                "dateTime": start_time,
                "timeZone": tz,
            }
            if end_time:
                event_body["end"] = {"dateTime": end_time, "timeZone": tz}
            else:
                event_body["end"] = {
                    "dateTime": (dt_start + timedelta(minutes=30)).isoformat(),
                    "timeZone": tz,
                }

        if attendees:
            event_body["attendees"] = [{"email": a} for a in attendees]

        event_body["reminders"] = {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": reminder_mins}],
        }

        created = state.calendar.events().insert(
            calendarId="primary", body=event_body
        ).execute()
        html_link = created.get("htmlLink", "")
        return f"Calendar event created: '{summary}' starting at {start_time}. Link: {html_link}"

    def _tool_list_calendar_events(self, args):
        state = GoogleMCPHandler.state
        assert state is not None
        state.ensure()

        days = int(args.get("days_ahead", 7))
        max_results = min(int(args.get("max_results", 25)), 250)
        now = datetime.now(timezone.utc).isoformat()
        end_window = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()

        res = state.calendar.events().list(
            calendarId="primary",
            timeMin=now,
            timeMax=end_window,
            maxResults=max_results,
            singleEvents=True,
            orderBy="startTime",
        ).execute()

        events = res.get("items", [])
        if not events:
            return f"No upcoming events in the next {days} day(s)."

        lines = []
        for ev in events[:max_results]:
            start_raw = ev.get("start", {})
            end_raw = ev.get("end", {})
            s = start_raw.get("dateTime") or start_raw.get("date", "?")
            e = end_raw.get("dateTime") or end_raw.get("date", "?")
            loc = ev.get("location", "")
            desc = (ev.get("description") or "")[:100]
            lines.append(f"{s} – {e} | {ev['summary']}" + (f" @ {loc}" if loc else "") + (f"\n  Notes: {desc}" if desc else ""))

        result = f"{len(lines)} event(s) in the next {days} day(s):\n" + "\n".join(lines)
        return _trim(result)

    def _tool_search_calendar(self, args):
        state = GoogleMCPHandler.state
        assert state is not None
        state.ensure()

        query = str(args["query"])
        days = int(args.get("days_ahead", 30))
        now = datetime.now(timezone.utc).isoformat()
        end_window = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()

        res = state.calendar.events().list(
            calendarId="primary",
            q=query,
            timeMin=now,
            timeMax=end_window,
            maxResults=50,
            singleEvents=True,
            orderBy="startTime",
        ).execute()

        events = res.get("items", [])
        if not events:
            return f"No events matching '{query}' in the next {days} day(s)."

        lines = []
        for ev in events[:50]:
            s = ev.get("start", {}).get("dateTime") or ev.get("start", {}).get("date", "?")
            loc = ev.get("location", "")
            lines.append(f"{s} | {ev['summary']}" + (f" @ {loc}" if loc else ""))

        result = f"{len(lines)} event(s) matching '{query}':\n" + "\n".join(lines)
        return _trim(result)

    # ── Response helpers ─────────────────────────────────────────────────────

    def _tool_result(self, req_id, text, *, error=False):
        self._json(200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": _trim(text)}],
                "isError": error,
            },
        })

    def _json(self, status, payload):
        encoded = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _sse(self, payload, *, session_id=None):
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

    @classmethod
    def _purge_sessions(cls):
        now = time.time()
        for sid in [k for k, v in list(cls.sessions.items()) if now - v > SESSION_TIMEOUT]:
            cls.sessions.pop(sid, None)

    def log_message(self, format, *args):  # noqa: A002
        return


def _trim(text):
    if len(text) <= MAX_RESULT_CHARS:
        return text
    return text[:MAX_RESULT_CHARS] + "\n...[truncated]"


# ── CLI ────────────────────────────────────────────────────────────────────────

def parse_args():
    parser = argparse.ArgumentParser(description="MCP server for Gmail drafts and Google Calendar.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--credentials", default=None, help="Path to OAuth Client ID JSON file.")
    parser.add_argument(
        "--token-path",
        default=str(Path(__file__).resolve().parent / ".google-oauth-token.json"),
        help="Path to store the cached OAuth token.",
    )
    return parser.parse_args()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = parse_args()

    state = GoogleState(args.credentials, args.token_path)
    GoogleMCPHandler.state = state

    # Do NOT pre-initialize auth at startup – the browser-based OAuth flow
    # would block the server. Auth happens lazily on first tool call.
    log.info("Google MCP starting – auth will complete on first tool call")

    server = ThreadingHTTPServer((args.host, args.port), GoogleMCPHandler)
    log.info("Google MCP listening on %s:%d", args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
