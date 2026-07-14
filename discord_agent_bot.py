#!/usr/bin/env python3

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
from pathlib import Path
import re
from collections import defaultdict
from typing import Any
from urllib import error, request

import discord


DEFAULT_AGENT_BASE_URL = "http://127.0.0.1:8905"
DEFAULT_TIMEOUT = int(os.environ.get("DISCORD_AGENT_TIMEOUT_SECS", "0"))
DEFAULT_MAX_HISTORY_MESSAGES = 200
DEFAULT_AGENT_MAX_TOKENS = int(os.environ.get("DISCORD_AGENT_MAX_TOKENS", "16384"))
DEFAULT_MAX_ASSISTANT_HISTORY_CHARS = int(os.environ.get("DISCORD_MAX_ASSISTANT_HISTORY_CHARS", "0"))
DEFAULT_ATTACHMENT_MAX_BYTES = int(os.environ.get("DISCORD_ATTACHMENT_MAX_BYTES", "200000"))
DEFAULT_ATTACHMENT_MAX_CHARS = int(os.environ.get("DISCORD_ATTACHMENT_MAX_CHARS", "12000"))
DEFAULT_HISTORY_STORE_PATH = os.environ.get(
    "DISCORD_HISTORY_STORE_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), ".discord-agent-history.json"),
)
TEXT_ATTACHMENT_EXTENSIONS = {
    ".txt",
    ".md",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".log",
    ".csv",
    ".tsv",
    ".xml",
    ".html",
    ".css",
    ".js",
    ".ts",
    ".jsx",
    ".tsx",
    ".py",
    ".rb",
    ".go",
    ".rs",
    ".java",
    ".c",
    ".cc",
    ".cpp",
    ".h",
    ".hpp",
    ".sh",
    ".sql",
}
DEFAULT_SYSTEM_PROMPT = (
    "You are CarrierTech - Assistant, a practical assistant running on a Linux server with MCP tools. "
    "You have an `execute_python` tool that runs Python on this server with pip, subprocesses, "
    "file I/O and network access; `brave_web_search` / `brave_local_search`; `fetch`; and Google Drive tools. "
    "When asked to build, install, set up, run or use something, ACTUALLY DO IT by calling tools. "
    "Never say 'I cannot execute code on your machine' — you can. Never dump a tutorial when the user "
    "asked for the thing itself. Write code to files in the workspace with execute_python and run it. "
    "Reply directly and concisely. Do NOT think out loud, narrate your plan, or produce internal monologue. "
    "Make one compact tool call at a time with minimal, strictly valid JSON arguments. "
    "If a task is broad, do the first concrete step, report what you did, then ask before continuing. "
    "Do not claim scans, indexes, inventories, totals, or completion unless tool results in this request prove it. "
    "Do not emit internal markup such as <tool_code>, <answer_summary>, XML tags, or wrapper metadata in the reply. "
    "Never write long planning paragraphs in your reply."
)
UNSTABLE_ASSISTANT_HISTORY_RE = re.compile(
    r"\b(phase complete|scan coverage|inventory|indexed|scanned|results summary|total summary|searchable inventory|all locations|go everywhere|shared drive)\b",
    re.IGNORECASE,
)
UNSUPPORTED_OPERATIONAL_CLAIM_RE = re.compile(
    r"(^\s*(done|fixed|complete|completed|rebuilt|rewrote|rewritten|updated|implemented|deployed|installed)\b"
    r"|^\s*yes[,!]\s"
    r"|^\s*the server\b"
    r"|^\s*server is\b"
    r"|^\s*all systems verified\b"
    r"|^\s*verified working\b"
    r"|^\s*the frontend\b"
    r"|^\s*frontend\b"
    r"|^\s*the (site|page|app|simulation|canvas)\b"
    r"|\btest results\b"
    r"|\bverified\b"
    r"|\bhard refresh\b"
    r"|\bGET /[A-Za-z0-9_./-]+\b"
    r"|\b200 OK\b"
    r"|\bWebSocket\b.*\bconnect)"
    ,
    re.IGNORECASE,
)
INTERNAL_TAG_BLOCK_RE = re.compile(
    r"<(tool[^>]*|answer_summary)[^>]*>.*?</\1>",
    re.IGNORECASE | re.DOTALL,
)
INTERNAL_TAG_INLINE_RE = re.compile(
    r"</?(tool[^>]*|answer_summary)[^>]*>",
    re.IGNORECASE,
)
BR_TAG_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("discord_agent_bot")


def http_json(
    url: str,
    *,
    method: str = "POST",
    payload: dict[str, Any] | None = None,
    timeout: int | None = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json")
    if payload is not None:
        req.add_header("Content-Type", "application/json")

    try:
        with request.urlopen(req, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} for {url}: {body}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"Failed to reach {url}: {exc}") from exc


def split_csv_ids(raw: str) -> set[int]:
    values: set[int] = set()
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        values.add(int(item))
    return values


def split_message(text: str, limit: int = 1900) -> list[str]:
    normalized = text.strip() or "[empty response]"
    if len(normalized) <= limit:
        return [normalized]

    chunks: list[str] = []
    remaining = normalized
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        split_at = remaining.rfind("\n", 0, limit)
        if split_at < limit // 2:
            split_at = remaining.rfind(" ", 0, limit)
        if split_at < limit // 2:
            split_at = limit
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()
    return chunks


def compact_history(messages: list[dict[str, str]], max_messages: int) -> list[dict[str, str]]:
    if len(messages) <= max_messages:
        return messages
    return messages[-max_messages:]


def sanitize_history(messages: list[dict[str, str]], max_assistant_chars: int) -> list[dict[str, str]]:
    sanitized: list[dict[str, str]] = []
    for message in messages:
        role = message.get("role", "")
        content = str(message.get("content") or "")
        if role == "user":
            sanitized.append({"role": "user", "content": content})
            continue
        if role != "assistant":
            continue
        if max_assistant_chars > 0 and len(content) > max_assistant_chars:
            content = content[:max_assistant_chars] + "\n...[history entry truncated]"
        if UNSTABLE_ASSISTANT_HISTORY_RE.search(content):
            continue
        if UNSUPPORTED_OPERATIONAL_CLAIM_RE.search(content):
            continue
        sanitized.append({"role": "assistant", "content": content})
    return sanitized


def has_successful_tool_result(tool_transcript: Any) -> bool:
    if not isinstance(tool_transcript, list):
        return False
    for entry in tool_transcript:
        if isinstance(entry, dict) and not entry.get("error"):
            return True
    return False


INLINE_TOOL_JSON_FENCE_RE = re.compile(
    r"```(?:json)?\s*\{[^`]*?\"(?:tool|name|function|tool_name)\"[^`]*?\}\s*```",
    re.IGNORECASE | re.DOTALL,
)
INLINE_TOOL_JSON_BARE_RE = re.compile(
    r"\{\s*\"(?:tool|name|function|tool_name)\"\s*:\s*\"[^\"]+\"\s*,\s*\"(?:arguments|parameters|args|input)\"\s*:\s*\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}\s*\}",
    re.IGNORECASE | re.DOTALL,
)
XML_TOOL_CALL_BLOCK_RE = re.compile(
    r"<tool_call>.*?</tool_call>",
    re.IGNORECASE | re.DOTALL,
)
# Qwen3.6 XML format: <function=NAME><parameter=KEY>VAL</parameter></function>
# — strip complete blocks first, then any orphaned closing tags
QWEN_FUNCTION_BLOCK_RE = re.compile(
    r"<function=[^>]*>.*?</function>",
    re.IGNORECASE | re.DOTALL,
)
QWEN_ORPHAN_TAG_RE = re.compile(
    r"</?(?:function(?:=[^>]*)?)>|</?parameter(?:=[^>]*)?>",
    re.IGNORECASE,
)


def sanitize_agent_reply(text: str) -> str:
    cleaned = BR_TAG_RE.sub("\n", text)
    cleaned = INTERNAL_TAG_BLOCK_RE.sub("", cleaned)
    cleaned = INTERNAL_TAG_INLINE_RE.sub("", cleaned)
    cleaned = INLINE_TOOL_JSON_FENCE_RE.sub("", cleaned)
    cleaned = INLINE_TOOL_JSON_BARE_RE.sub("", cleaned)
    cleaned = XML_TOOL_CALL_BLOCK_RE.sub("", cleaned)
    cleaned = QWEN_FUNCTION_BLOCK_RE.sub("", cleaned)
    cleaned = QWEN_ORPHAN_TAG_RE.sub("", cleaned)
    # Strip any tool-transcript block the model may have copied from history
    cleaned = re.sub(r"\n?\[tool calls this turn\][\s\S]*", "", cleaned)
    cleaned = re.sub(r"\n?---\s*tool calls[\s\S]*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def is_supported_text_attachment(attachment: discord.Attachment) -> bool:
    suffix = Path(attachment.filename).suffix.lower()
    if suffix in TEXT_ATTACHMENT_EXTENSIONS:
        return True
    content_type = (attachment.content_type or "").lower()
    return content_type.startswith("text/") or content_type in {
        "application/json",
        "application/xml",
        "application/javascript",
    }


def trim_attachment_text(text: str, max_chars: int) -> str:
    normalized = text.strip()
    if len(normalized) <= max_chars:
        return normalized
    return normalized[:max_chars] + "\n...[attachment truncated]"


def format_agent_error(exc: Exception) -> str:
    text = str(exc)
    if "timed out" in text.lower():
        return (
            "The agent timed out waiting for llama-server. "
            "This usually means the model is generating too much or reasoning for too long. "
            "Try a narrower request, or raise LLAMA_REQUEST_TIMEOUT_SECS if the model is just slow."
        )
    if "Failed to parse tool call arguments as JSON" in text:
        return (
            "The model tried to make a tool call with malformed JSON. "
            "I updated the bot prompt to push smaller, phased tool usage. "
            "Retry the request and ask for step 1 first if it is still too broad."
        )
    compact = re.sub(r"\s+", " ", text).strip()
    if len(compact) > 300:
        compact = compact[:297] + "..."
    return f"Agent request failed: {compact}"


class AgentDiscordBot(discord.Client):
    def __init__(
        self,
        *,
        agent_base_url: str,
        model: str | None,
        system_prompt: str,
        allowed_channel_ids: set[int],
        max_history_messages: int,
        agent_timeout_secs: int,
        agent_max_tokens: int,
        max_assistant_history_chars: int,
        attachment_max_bytes: int,
        attachment_max_chars: int,
        history_store_path: str | None,
    ) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.guilds = True
        intents.messages = True
        super().__init__(intents=intents)
        self.agent_chat_url = f"{agent_base_url.rstrip('/')}/v1/chat/completions"
        self.model = model
        self.system_prompt = system_prompt
        self.allowed_channel_ids = allowed_channel_ids
        self.max_history_messages = max_history_messages
        self.agent_timeout_secs = agent_timeout_secs
        self.agent_max_tokens = agent_max_tokens
        self.max_assistant_history_chars = max_assistant_history_chars
        self.attachment_max_bytes = attachment_max_bytes
        self.attachment_max_chars = attachment_max_chars
        self.history_store_path = history_store_path
        self.histories: dict[str, list[dict[str, str]]] = defaultdict(list)
        self._load_histories()
        # Outbox: directory polled for queued file deliveries from MCP tools
        self.outbox_dir = Path(os.environ.get(
            "DISCORD_FILE_QUEUE_DIR",
            "/home/server/Desktop/Agent/.discord-outbox",
        ))
        self.outbox_dir.mkdir(parents=True, exist_ok=True)
        # Last-active channel per author-id; the outbox sends to the most recently active channel
        # by default (so "send me this screenshot" lands in whatever DM/channel asked for it).
        self._last_channel_id: int | None = None
        # Fallback delivery target if no message has been seen yet this session
        fallback = os.environ.get("DISCORD_FILE_DROP_CHANNEL_ID", "").strip()
        self._fallback_channel_id: int | None = int(fallback) if fallback.isdigit() else None

    async def setup_hook(self) -> None:
        # Background poller for the outbox
        self.loop.create_task(self._outbox_worker())

    async def _outbox_worker(self) -> None:
        await self.wait_until_ready()
        log.info("Outbox watcher started: %s", self.outbox_dir)
        while not self.is_closed():
            try:
                entries = sorted(self.outbox_dir.glob("*.json"))
                for entry in entries:
                    try:
                        record = json.loads(entry.read_text())
                    except Exception:
                        log.exception("Bad outbox entry, deleting: %s", entry)
                        entry.unlink(missing_ok=True)
                        continue
                    channel_id = record.get("channel_id") or self._last_channel_id or self._fallback_channel_id
                    if not channel_id:
                        log.warning("Outbox entry %s has no channel and no last-active; skipping for now", entry.name)
                        # Don't delete -- retry later once a channel becomes active
                        break
                    try:
                        channel = self.get_channel(int(channel_id)) or await self.fetch_channel(int(channel_id))
                        file_path = record.get("file_path")
                        caption = record.get("caption") or ""
                        if file_path and os.path.exists(file_path):
                            await channel.send(content=caption[:1900] if caption else None, file=discord.File(file_path))
                            log.info("Outbox delivered %s to channel %s", os.path.basename(file_path), channel_id)
                        else:
                            await channel.send(f"[outbox] file vanished before delivery: {file_path}")
                    except Exception:
                        log.exception("Failed to deliver outbox entry %s", entry.name)
                    finally:
                        entry.unlink(missing_ok=True)
            except Exception:
                log.exception("Outbox worker loop error")
            await asyncio.sleep(2.0)

    async def on_ready(self) -> None:
        user = self.user
        log.info("Discord bot logged in as %s (%s)", user, getattr(user, "id", "unknown"))
        if self.allowed_channel_ids:
            log.info("Listening in configured channels: %s", ", ".join(str(channel_id) for channel_id in sorted(self.allowed_channel_ids)))
        else:
            log.info("Listening in DMs and when mentioned in guild channels")

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or self.user is None:
            return

        conversation_key = self._conversation_key(message)
        if conversation_key is None:
            return

        # Remember this channel as the default outbox target for file deliveries
        try:
            self._last_channel_id = message.channel.id
        except Exception:
            pass

        content = await self._extract_prompt(message)
        if not content:
            return

        if content.lower() in {"!reset", "/reset", "reset"}:
            self.histories.pop(conversation_key, None)
            self._save_histories()
            await message.reply("Conversation history cleared.", mention_author=False)
            return

        async with message.channel.typing():
            try:
                reply = await asyncio.to_thread(self._query_agent, conversation_key, content)
            except Exception as exc:
                log.exception("Agent request failed")
                for chunk in split_message(format_agent_error(exc)):
                    await message.reply(chunk, mention_author=False)
                return

        for chunk in split_message(reply):
            await message.reply(chunk, mention_author=False)

    def _conversation_key(self, message: discord.Message) -> str | None:
        if message.guild is None:
            return f"dm:{message.channel.id}"

        if self.allowed_channel_ids:
            if message.channel.id not in self.allowed_channel_ids:
                return None
            return f"channel:{message.channel.id}"

        if self.user not in message.mentions:
            return None
        return f"channel:{message.channel.id}"

    async def _extract_prompt(self, message: discord.Message) -> str:
        content = message.content.strip()
        if message.guild is not None and self.user is not None and not self.allowed_channel_ids:
            mention_pattern = rf"^<@!?{self.user.id}>\s*"
            content = re.sub(mention_pattern, "", content).strip()

        attachment_sections: list[str] = []
        skipped_attachments: list[str] = []
        for attachment in message.attachments:
            if attachment.size > self.attachment_max_bytes:
                skipped_attachments.append(f"{attachment.filename} (too large)")
                continue
            if not is_supported_text_attachment(attachment):
                skipped_attachments.append(f"{attachment.filename} (unsupported type)")
                continue
            try:
                raw = await attachment.read()
            except Exception as exc:
                log.warning("Failed to read attachment %s: %s", attachment.filename, exc)
                skipped_attachments.append(f"{attachment.filename} (read failed)")
                continue

            text = trim_attachment_text(raw.decode("utf-8", errors="replace"), self.attachment_max_chars)
            if not text:
                skipped_attachments.append(f"{attachment.filename} (empty)")
                continue
            attachment_sections.append(
                "Attachment: "
                f"{attachment.filename}\n"
                "```text\n"
                f"{text}\n"
                "```"
            )

        parts = [part for part in [content] if part]
        if attachment_sections:
            parts.append("Attached context:\n\n" + "\n\n".join(attachment_sections))
        if skipped_attachments:
            parts.append("Skipped attachments: " + ", ".join(skipped_attachments))
        return "\n\n".join(parts).strip()

    def _query_agent(self, conversation_key: str, user_text: str) -> str:
        history = list(self.histories[conversation_key])
        sanitized_history = sanitize_history(history, self.max_assistant_history_chars)
        messages: list[dict[str, str]] = [{"role": "system", "content": self.system_prompt}]
        messages.extend(sanitized_history)
        messages.append({"role": "user", "content": user_text})

        payload: dict[str, Any] = {
            "messages": messages,
            "stream": False,
        }
        if self.model:
            payload["model"] = self.model
        if self.agent_max_tokens > 0:
            payload["max_tokens"] = self.agent_max_tokens

        response = http_json(
            self.agent_chat_url,
            payload=payload,
            timeout=self.agent_timeout_secs if self.agent_timeout_secs > 0 else None,
        )
        choices = response.get("choices") or []
        if not choices:
            raise RuntimeError(f"Unexpected agent response: {response}")
        assistant_message = choices[0].get("message") or {}
        reply = str(assistant_message.get("content") or "").strip()
        if not reply:
            # Fallback for reasoning/thinking models that put their output in
            # reasoning_content when content is empty (e.g. Gemma 4, DeepSeek-R1).
            reply = str(assistant_message.get("reasoning_content") or "").strip()
        reply = sanitize_agent_reply(reply)
        tool_transcript = response.get("tool_transcript") or []
        if UNSUPPORTED_OPERATIONAL_CLAIM_RE.search(reply) and not has_successful_tool_result(tool_transcript):
            log.warning("Dropping unsupported operational claim from agent reply with no successful tool transcript")
            reply = (
                "I didn't verify that. The agent returned no successful tool-backed result, "
                "so I'm not going to claim the server is fixed or running. Send `reset` and retry."
            )
        if not reply:
            reply = "[agent returned an empty response]"

        # Compose what gets stored. The tool transcript is stored as a SEPARATE
        # system message (not appended to the assistant text) so the model does not
        # learn to copy that format into its own replies.

        new_msgs: list[dict] = [
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": reply},
        ]
        if isinstance(tool_transcript, list) and tool_transcript:
            lines = ["[Tool calls made in previous assistant turn:"]
            for entry in tool_transcript:
                if not isinstance(entry, dict):
                    continue
                tool = entry.get("tool", "?")
                args = entry.get("arguments", {})
                try:
                    args_str = json.dumps(args, ensure_ascii=False)
                except Exception:
                    args_str = str(args)
                if len(args_str) > 500:
                    args_str = args_str[:497] + "..."
                result = str(entry.get("result", ""))
                if len(result) > 600:
                    result = result[:597] + "..."
                lines.append(f"  {tool}({args_str}) -> {result}")
            lines.append("]")
            new_msgs.append({"role": "system", "content": "\n".join(lines)})

        updated_history = history + new_msgs
        self.histories[conversation_key] = compact_history(updated_history, self.max_history_messages)
        self._save_histories()
        return reply

    def _load_histories(self) -> None:
        path = self.history_store_path
        if not path or not os.path.exists(path):
            return
        try:
            changed = False
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                for key, msgs in data.items():
                    if isinstance(msgs, list):
                        filtered = [m for m in msgs if isinstance(m, dict) and "role" in m and "content" in m]
                        sanitized = sanitize_history(filtered, self.max_assistant_history_chars)
                        if len(sanitized) != len(filtered):
                            changed = True
                        self.histories[key] = sanitized
                log.info("Loaded %d conversation(s) from %s", len(self.histories), path)
                if changed:
                    self._save_histories()
        except Exception as exc:
            log.warning("Failed to load history store %s: %s", path, exc)

    def _save_histories(self) -> None:
        path = self.history_store_path
        if not path:
            return
        try:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(dict(self.histories), fh, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception as exc:
            log.warning("Failed to save history store %s: %s", path, exc)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Discord relay for the CarrierTech MCP-backed agent")
    parser.add_argument("--discord-token", default=os.environ.get("DISCORD_TOKEN"))
    parser.add_argument("--agent-base-url", default=os.environ.get("AGENT_BASE_URL", DEFAULT_AGENT_BASE_URL))
    parser.add_argument("--model", default=os.environ.get("LLAMA_MODEL"))
    parser.add_argument("--channel-ids", default=os.environ.get("DISCORD_CHANNEL_IDS", ""))
    parser.add_argument(
        "--system-prompt",
        default=os.environ.get("DISCORD_SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT),
    )
    parser.add_argument(
        "--max-history-messages",
        type=int,
        default=int(os.environ.get("DISCORD_MAX_HISTORY_MESSAGES", str(DEFAULT_MAX_HISTORY_MESSAGES))),
    )
    parser.add_argument(
        "--agent-timeout-secs",
        type=int,
        default=int(os.environ.get("DISCORD_AGENT_TIMEOUT_SECS", str(DEFAULT_TIMEOUT))),
    )
    parser.add_argument(
        "--agent-max-tokens",
        type=int,
        default=DEFAULT_AGENT_MAX_TOKENS,
    )
    parser.add_argument(
        "--max-assistant-history-chars",
        type=int,
        default=DEFAULT_MAX_ASSISTANT_HISTORY_CHARS,
    )
    parser.add_argument(
        "--attachment-max-bytes",
        type=int,
        default=DEFAULT_ATTACHMENT_MAX_BYTES,
    )
    parser.add_argument(
        "--attachment-max-chars",
        type=int,
        default=DEFAULT_ATTACHMENT_MAX_CHARS,
    )
    parser.add_argument(
        "--history-store-path",
        default=DEFAULT_HISTORY_STORE_PATH,
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if not args.discord_token:
        raise SystemExit("DISCORD_TOKEN is required")

    allowed_channel_ids = split_csv_ids(args.channel_ids) if args.channel_ids else set()
    bot = AgentDiscordBot(
        agent_base_url=args.agent_base_url,
        model=args.model,
        system_prompt=args.system_prompt,
        allowed_channel_ids=allowed_channel_ids,
        max_history_messages=max(2, args.max_history_messages),
        agent_timeout_secs=max(0, args.agent_timeout_secs),
        agent_max_tokens=max(0, args.agent_max_tokens),
        max_assistant_history_chars=max(0, args.max_assistant_history_chars),
        attachment_max_bytes=max(1024, args.attachment_max_bytes),
        attachment_max_chars=max(500, args.attachment_max_chars),
        history_store_path=args.history_store_path or None,
    )
    bot.run(args.discord_token, log_handler=None)


if __name__ == "__main__":
    main()