#!/usr/bin/env python3

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib import error, request


DEFAULT_MCP_URL = "http://127.0.0.1:8901/mcp"
DEFAULT_LLM_URL = "http://127.0.0.1:8080/v1/chat/completions"
DEFAULT_STATE_PATH = ".cache/gdrive-summary-state.json"
DEFAULT_OUTPUT_PATH = "carriertech-gdrive-summary.md"
DEFAULT_MODEL = "gemma-4-31B-it-Q4_K_M.gguf"
DEFAULT_SUMMARY_FILE_NAME = "CarrierTech AI Drive Summary.md"

GOOGLE_DOC_MIME = "application/vnd.google-apps.document"
GOOGLE_SHEET_MIME = "application/vnd.google-apps.spreadsheet"
GOOGLE_SLIDES_MIME = "application/vnd.google-apps.presentation"
GOOGLE_FOLDER_MIME = "application/vnd.google-apps.folder"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=True)
        handle.write("\n")


def http_json(url: str, payload: dict[str, Any], headers: Optional[dict[str, str]] = None) -> tuple[dict[str, Any], dict[str, str]]:
    data = json.dumps(payload).encode("utf-8")
    req = request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json, text/event-stream")
    if headers:
        for key, value in headers.items():
            req.add_header(key, value)
    try:
        with request.urlopen(req, timeout=120) as response:
            raw = response.read().decode("utf-8")
            parsed = parse_mcp_http_body(raw, response.headers.get("Content-Type", ""))
            return parsed, dict(response.headers.items())
    except error.HTTPError as exc:
        details = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} for {url}: {details}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"Failed to reach {url}: {exc}") from exc


def normalize_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, indent=2, ensure_ascii=True)


def parse_mcp_http_body(raw: str, content_type: str) -> dict[str, Any]:
    if not raw.strip():
        return {}

    if "text/event-stream" not in content_type:
        return json.loads(raw)

    for line in raw.splitlines():
        if line.startswith("data: "):
            return json.loads(line[6:])

    raise RuntimeError("MCP SSE response did not contain a data payload")


class MCPHttpClient:
    def __init__(self, mcp_url: str):
        self.mcp_url = mcp_url
        self.session_id: Optional[str] = None
        self.request_id = 1

    def initialize(self) -> None:
        payload = {
            "jsonrpc": "2.0",
            "id": self.request_id,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "gdrive-summary-service", "version": "0.1.0"},
            },
        }
        self.request_id += 1
        response, headers = http_json(self.mcp_url, payload)
        if "error" in response:
            raise RuntimeError(f"MCP initialize failed: {response['error']}")
        self.session_id = headers.get("mcp-session-id") or headers.get("Mcp-Session-Id")
        notify_payload = {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
            "params": {},
        }
        notify_headers = {"mcp-session-id": self.session_id} if self.session_id else None
        http_json(self.mcp_url, notify_payload, notify_headers)

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        if self.session_id is None:
            self.initialize()
        payload = {
            "jsonrpc": "2.0",
            "id": self.request_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        self.request_id += 1
        response, _headers = http_json(self.mcp_url, payload, {"mcp-session-id": self.session_id or ""})
        if "error" in response:
            raise RuntimeError(f"MCP tool '{name}' failed: {response['error']}")
        return self._extract_result(response.get("result", {}))

    def _extract_result(self, result: dict[str, Any]) -> Any:
        if "structuredContent" in result:
            return result["structuredContent"]
        content = result.get("content")
        if not isinstance(content, list):
            return result
        text_parts: list[str] = []
        non_text_parts: list[dict[str, Any]] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                text_parts.append(str(item.get("text", "")))
            else:
                non_text_parts.append(item)
        text = "\n".join(part for part in text_parts if part)
        if text.strip():
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text
        return non_text_parts or result


class LlamaSummarizer:
    def __init__(self, api_url: str, model: str):
        self.api_url = api_url
        self.model = model

    def summarize(self, system_prompt: str, user_prompt: str, max_tokens: int = 700) -> str:
        payload = {
            "model": self.model,
            "temperature": 0.2,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        response, _headers = http_json(self.api_url, payload)
        try:
            return response["choices"][0]["message"]["content"].strip()
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"Unexpected llama-server response: {response}") from exc


def flatten_rows(value: Any, depth: int = 0) -> str:
    if depth > 4:
        return normalize_text(value)
    if isinstance(value, list):
        lines = [flatten_rows(item, depth + 1) for item in value[:20]]
        return "\n".join(line for line in lines if line)
    if isinstance(value, dict):
        if "values" in value:
            return flatten_rows(value["values"], depth + 1)
        parts = []
        for key, item in list(value.items())[:20]:
            parts.append(f"{key}: {flatten_rows(item, depth + 1)}")
        return "\n".join(parts)
    return str(value)


def clean_markdown_excerpt(text: str, max_chars: int) -> str:
    compact = re.sub(r"\n{3,}", "\n\n", text).strip()
    return compact[:max_chars]


def normalize_listing(result: Any) -> list[dict[str, Any]]:
    if isinstance(result, list):
        items = result
    elif isinstance(result, dict):
        for key in ("files", "items", "results"):
            if isinstance(result.get(key), list):
                items = result[key]
                break
        else:
            items = []
    else:
        items = []

    normalized: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        file_id = item.get("id") or item.get("fileId")
        name = item.get("name") or item.get("title")
        if not file_id or not name:
            continue
        normalized.append(
            {
                "id": str(file_id),
                "name": str(name),
                "mimeType": str(item.get("mimeType", "")),
                "modifiedTime": str(item.get("modifiedTime", item.get("modified_at", ""))),
                "webViewLink": str(item.get("webViewLink", item.get("url", ""))),
                "parents": item.get("parents", []),
            }
        )
    return normalized


def parse_sheet_title(info: Any) -> Optional[str]:
    if isinstance(info, dict):
        sheets = info.get("sheets")
        if isinstance(sheets, list):
            for sheet in sheets:
                if isinstance(sheet, dict):
                    props = sheet.get("properties", sheet)
                    title = props.get("title") if isinstance(props, dict) else None
                    if isinstance(title, str) and title:
                        return title
    return None


def read_local_file(path: Path, max_chars: int) -> str:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
    return clean_markdown_excerpt(text, max_chars)


@dataclass
class ServiceConfig:
    mcp_url: str
    llama_url: str
    model: str
    folder_id: Optional[str]
    query: Optional[str]
    raw_query: bool
    output_path: Path
    state_path: Path
    drive_summary_name: Optional[str]
    poll_interval: int
    max_files: int
    max_content_chars: int
    watch: bool


class GDriveSummaryService:
    def __init__(self, config: ServiceConfig):
        self.config = config
        self.mcp = MCPHttpClient(config.mcp_url)
        self.summarizer = LlamaSummarizer(config.llama_url, config.model)

    def _fetch_listing_page(
        self,
        folder_id: Optional[str],
        page_token: Optional[str],
        page_size: int,
        query: Optional[str] = None,
        raw_query: bool = False,
    ) -> tuple[list[dict[str, Any]], Optional[str]]:
        """Fetch one page of Drive listings. Returns (files, next_page_token)."""
        if query:
            args: dict[str, Any] = {
                "query": query,
                "pageSize": page_size,
                "rawQuery": raw_query,
            }
            if page_token:
                args["pageToken"] = page_token
            result = self.mcp.call_tool("search", args)
        else:
            args = {"pageSize": page_size}
            if folder_id:
                args["folderId"] = folder_id
            if page_token:
                args["pageToken"] = page_token
            result = self.mcp.call_tool("listFolder", args)
        files = normalize_listing(result)
        next_token: Optional[str] = result.get("nextPageToken") if isinstance(result, dict) else None
        return files, next_token

    def list_files(self) -> list[dict[str, Any]]:
        """List all Drive files, paginating and recursing into subfolders."""
        all_files: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        if self.config.query:
            page_token: Optional[str] = None
            while len(all_files) < self.config.max_files:
                batch, page_token = self._fetch_listing_page(
                    None,
                    page_token,
                    min(100, self.config.max_files - len(all_files)),
                    query=self.config.query,
                    raw_query=self.config.raw_query,
                )
                for f in batch:
                    if f["id"] not in seen_ids:
                        seen_ids.add(f["id"])
                        all_files.append(f)
                if not page_token or not batch:
                    break
        else:
            # BFS: paginate the root/specified folder then recurse into subfolders
            folder_queue: list[Optional[str]] = [self.config.folder_id]
            visited_folders: set[str] = set()
            while folder_queue and len(all_files) < self.config.max_files:
                fid = folder_queue.pop(0)
                if fid is not None:
                    if fid in visited_folders:
                        continue
                    visited_folders.add(fid)
                page_token = None
                while len(all_files) < self.config.max_files:
                    batch, page_token = self._fetch_listing_page(
                        fid,
                        page_token,
                        min(100, self.config.max_files - len(all_files)),
                    )
                    for f in batch:
                        if f["id"] in seen_ids:
                            continue
                        seen_ids.add(f["id"])
                        if f["mimeType"] == GOOGLE_FOLDER_MIME:
                            folder_queue.append(f["id"])
                        else:
                            all_files.append(f)
                    if not page_token or not batch:
                        break

        # Sort newest-modified first so recently updated files are prioritized
        all_files.sort(key=lambda x: x.get("modifiedTime", ""), reverse=True)
        return all_files[: self.config.max_files]

    def fetch_file_excerpt(self, item: dict[str, Any]) -> str:
        mime_type = item.get("mimeType", "")
        file_id = item["id"]

        if mime_type == GOOGLE_DOC_MIME:
            result = self.mcp.call_tool(
                "readGoogleDoc",
                {"documentId": file_id, "format": "markdown", "maxLength": self.config.max_content_chars},
            )
            return clean_markdown_excerpt(normalize_text(result), self.config.max_content_chars)

        if mime_type == GOOGLE_SHEET_MIME:
            info = self.mcp.call_tool("getSpreadsheetInfo", {"spreadsheetId": file_id})
            first_sheet = parse_sheet_title(info)
            excerpt = normalize_text(info)
            if first_sheet:
                cells = self.mcp.call_tool(
                    "getGoogleSheetContent",
                    {"spreadsheetId": file_id, "range": f"{first_sheet}!A1:Z40"},
                )
                excerpt += "\n\nPreview:\n" + flatten_rows(cells)
            return clean_markdown_excerpt(excerpt, self.config.max_content_chars)

        if mime_type == GOOGLE_SLIDES_MIME:
            result = self.mcp.call_tool("getGoogleSlidesContent", {"presentationId": file_id})
            return clean_markdown_excerpt(normalize_text(result), self.config.max_content_chars)

        if any(mime_type.startswith(prefix) for prefix in ("text/", "application/json")) or item["name"].endswith((".md", ".txt", ".json")):
            with tempfile.TemporaryDirectory(prefix="gdrive-summary-") as temp_dir:
                local_path = Path(temp_dir) / item["name"]
                self.mcp.call_tool(
                    "downloadFile",
                    {"fileId": file_id, "localPath": str(local_path), "overwrite": True},
                )
                return read_local_file(local_path, self.config.max_content_chars)

        metadata = {
            "name": item["name"],
            "mimeType": mime_type,
            "modifiedTime": item.get("modifiedTime", ""),
            "webViewLink": item.get("webViewLink", ""),
        }
        return clean_markdown_excerpt(normalize_text(metadata), self.config.max_content_chars)

    def summarize_item(self, item: dict[str, Any], excerpt: str) -> str:
        system_prompt = (
            "You summarize internal company files for an AI context document. "
            "Produce compact markdown with: purpose, important facts, dates, owners, status, and next actions if present. "
            "Do not invent missing details."
        )
        user_prompt = (
            f"File name: {item['name']}\n"
            f"Mime type: {item.get('mimeType', '')}\n"
            f"Modified: {item.get('modifiedTime', '')}\n\n"
            "Summarize this file for CarrierTech operating context.\n\n"
            f"Content excerpt:\n{excerpt}"
        )
        return self.summarizer.summarize(system_prompt, user_prompt, max_tokens=500)

    def summarize_collection(self, file_entries: list[dict[str, Any]]) -> str:
        system_prompt = (
            "You are creating a current-state company briefing from per-file summaries. "
            "Write compact markdown sections for current priorities, active workstreams, important documents, recent changes, and gaps or stale areas."
        )
        lines = []
        for entry in file_entries:
            lines.append(
                f"File: {entry['name']}\n"
                f"Modified: {entry.get('modifiedTime', '')}\n"
                f"Summary:\n{entry['summary']}"
            )
        user_prompt = "Combine these file summaries into a concise Drive briefing for CarrierTech:\n\n" + "\n\n---\n\n".join(lines)
        return self.summarizer.summarize(system_prompt, user_prompt, max_tokens=900)

    def render_markdown(
        self,
        aggregate_summary: str,
        entries: list[dict[str, Any]],
        new_file_names: Optional[list[str]] = None,
    ) -> str:
        header = [
            "# CarrierTech Google Drive Summary",
            "",
            f"Generated: {utc_now()}",
            f"Source MCP: {self.config.mcp_url}",
            "",
        ]
        if new_file_names:
            header += [
                "## New Files (this run)",
                "",
                *[f"- {name}" for name in new_file_names],
                "",
            ]
        header += [
            "## Aggregate Summary",
            "",
            aggregate_summary.strip(),
            "",
            "## File Summaries",
            "",
        ]
        sections = []
        for entry in entries:
            sections.extend(
                [
                    f"### {entry['name']}",
                    "",
                    f"- File ID: {entry['id']}",
                    f"- Mime Type: {entry.get('mimeType', '')}",
                    f"- Modified: {entry.get('modifiedTime', '')}",
                    *( [f"- Link: {entry['webViewLink']}"] if entry.get("webViewLink") else [] ),
                    "",
                    entry["summary"].strip(),
                    "",
                ]
            )
        return "\n".join(header + sections).strip() + "\n"

    def maybe_write_back_to_drive(self, markdown: str) -> None:
        if not self.config.drive_summary_name:
            return
        escaped_name = self.config.drive_summary_name.replace("'", "\\'")
        query_parts = [f"name = '{escaped_name}'", "trashed = false"]
        if self.config.folder_id:
            query_parts.append(f"'{self.config.folder_id}' in parents")
        raw_query = " and ".join(query_parts)
        search_result = self.mcp.call_tool(
            "search",
            {"query": raw_query, "rawQuery": True, "pageSize": 5},
        )
        items = normalize_listing(search_result)
        if items:
            self.mcp.call_tool(
                "updateTextFile",
                {
                    "fileId": items[0]["id"],
                    "content": markdown,
                    "name": self.config.drive_summary_name,
                },
            )
            return
        args: dict[str, Any] = {"name": self.config.drive_summary_name, "content": markdown}
        if self.config.folder_id:
            args["parentFolderId"] = self.config.folder_id
        self.mcp.call_tool("createTextFile", args)

    def run_once(self) -> tuple[bool, list[str]]:
        state = load_json(self.config.state_path)
        previous_files = state.get("files", {}) if isinstance(state.get("files"), dict) else {}
        files = self.list_files()

        next_files: dict[str, Any] = {}
        changed = False
        file_entries: list[dict[str, Any]] = []

        new_file_names: list[str] = []
        for item in files:
            cached = previous_files.get(item["id"], {}) if isinstance(previous_files, dict) else {}
            if cached.get("modifiedTime") == item.get("modifiedTime") and cached.get("summary"):
                merged = dict(cached)
                merged.update(item)
            else:
                if item["id"] not in previous_files:
                    new_file_names.append(item["name"])
                excerpt = self.fetch_file_excerpt(item)
                summary = self.summarize_item(item, excerpt)
                merged = dict(item)
                merged.update({"excerptHash": sha256_text(excerpt), "summary": summary})
                changed = True
            next_files[item["id"]] = merged
            file_entries.append(merged)

        removed_ids = set(previous_files.keys()) - set(next_files.keys()) if isinstance(previous_files, dict) else set()
        if removed_ids:
            changed = True

        aggregate_input_hash = sha256_text(json.dumps(file_entries, sort_keys=True, ensure_ascii=True))
        if not changed and state.get("aggregate", {}).get("inputHash") == aggregate_input_hash:
            aggregate_summary = state.get("aggregate", {}).get("summary", "")
        else:
            aggregate_summary = self.summarize_collection(file_entries)
            changed = True

        markdown = self.render_markdown(aggregate_summary, file_entries, new_file_names)
        self.config.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.config.output_path.write_text(markdown, encoding="utf-8")
        self.maybe_write_back_to_drive(markdown)

        save_json(
            self.config.state_path,
            {
                "generatedAt": utc_now(),
                "source": {
                    "mcpUrl": self.config.mcp_url,
                    "folderId": self.config.folder_id,
                    "query": self.config.query,
                },
                "aggregate": {"summary": aggregate_summary, "inputHash": aggregate_input_hash},
                "files": next_files,
            },
        )
        return changed, new_file_names

    def run(self) -> None:
        while True:
            changed, new_files = self.run_once()
            if new_files:
                names = ", ".join(new_files[:5]) + ("..." if len(new_files) > 5 else "")
                status = f"updated ({len(new_files)} new: {names})"
            elif changed:
                status = "updated"
            else:
                status = "unchanged"
            print(f"[{utc_now()}] Summary {status} -> {self.config.output_path}")
            if not self.config.watch:
                return
            time.sleep(self.config.poll_interval)


def parse_args() -> ServiceConfig:
    parser = argparse.ArgumentParser(description="Summarize Google Drive content through a Google Drive MCP server.")
    parser.add_argument("--mcp-url", default=os.environ.get("GOOGLE_DRIVE_MCP_URL", DEFAULT_MCP_URL))
    parser.add_argument("--llama-url", default=os.environ.get("LLAMA_API_URL", DEFAULT_LLM_URL))
    parser.add_argument("--model", default=os.environ.get("LLAMA_MODEL", DEFAULT_MODEL))
    parser.add_argument("--folder-id", default=os.environ.get("GDRIVE_FOLDER_ID"))
    parser.add_argument("--query", default=os.environ.get("GDRIVE_QUERY"))
    parser.add_argument(
        "--raw-query",
        action="store_true",
        default=os.environ.get("GDRIVE_QUERY_RAW", "").lower() in {"1", "true", "yes", "on"},
        help="Treat --query as a raw Google Drive API query instead of plain full-text search.",
    )
    parser.add_argument("--output", default=os.environ.get("GDRIVE_SUMMARY_OUTPUT", DEFAULT_OUTPUT_PATH))
    parser.add_argument("--state-path", default=os.environ.get("GDRIVE_SUMMARY_STATE", DEFAULT_STATE_PATH))
    parser.add_argument(
        "--drive-summary-name",
        default=os.environ.get("GDRIVE_SUMMARY_NAME", DEFAULT_SUMMARY_FILE_NAME),
        help="Name of the markdown summary file to create/update in Drive. Use an empty string to disable write-back.",
    )
    parser.add_argument("--watch", action="store_true", help="Run continuously and refresh every --poll-interval seconds.")
    parser.add_argument("--poll-interval", type=int, default=int(os.environ.get("GDRIVE_SUMMARY_POLL", "900")))
    parser.add_argument("--max-files", type=int, default=int(os.environ.get("GDRIVE_SUMMARY_MAX_FILES", "200")))
    parser.add_argument("--max-content-chars", type=int, default=int(os.environ.get("GDRIVE_SUMMARY_MAX_CONTENT", "12000")))
    args = parser.parse_args()

    if not args.folder_id and not args.query:
        print("Set --folder-id or --query so the service knows what part of Drive to summarize.", file=sys.stderr)
        sys.exit(2)

    return ServiceConfig(
        mcp_url=args.mcp_url,
        llama_url=args.llama_url,
        model=args.model,
        folder_id=args.folder_id,
        query=args.query,
        raw_query=bool(args.raw_query),
        output_path=Path(args.output),
        state_path=Path(args.state_path),
        drive_summary_name=args.drive_summary_name or None,
        poll_interval=args.poll_interval,
        max_files=args.max_files,
        max_content_chars=args.max_content_chars,
        watch=bool(args.watch),
    )


def main() -> None:
    config = parse_args()
    service = GDriveSummaryService(config)
    service.run()


if __name__ == "__main__":
    main()