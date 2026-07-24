#!/usr/bin/env python3

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import logging
import os
import re
import socket
import threading
from typing import Any
from urllib import error, request

# Force IPv4-only: Telegram API IPv6 often times out on dual-stack networks
_orig_getaddrinfo = socket.getaddrinfo


def _ipv4_getaddrinfo(*args, **kwargs):
    results = _orig_getaddrinfo(*args, **kwargs)
    return [r for r in results if r[0] == socket.AF_INET]


socket.getaddrinfo = _ipv4_getaddrinfo

from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import Application, ContextTypes, MessageHandler, filters

from chat_memory import ChatMemory


DEFAULT_AGENT_BASE_URL = "http://127.0.0.1:8905"
DEFAULT_TIMEOUT = int(os.environ.get("TELEGRAM_AGENT_TIMEOUT_SECS", "0"))
DEFAULT_RECENT_WINDOW = int(os.environ.get("TELEGRAM_RECENT_WINDOW", "10"))
DEFAULT_RECALL_LIMIT = int(os.environ.get("TELEGRAM_RECALL_LIMIT", "4"))
DEFAULT_AGENT_MAX_TOKENS = int(os.environ.get("TELEGRAM_AGENT_MAX_TOKENS", "16384"))
DEFAULT_MAX_ASSISTANT_HISTORY_CHARS = int(os.environ.get("TELEGRAM_MAX_ASSISTANT_HISTORY_CHARS", "0"))
# Cap the tool-transcript note stored after each agent turn — long tool chains
# otherwise bloat history far past max_assistant_history_chars when folded.
TOOL_NOTE_MAX_CHARS = int(os.environ.get("TELEGRAM_TOOL_NOTE_MAX_CHARS", "4000"))
DEFAULT_MEMORY_DB_PATH = os.environ.get(
    "TELEGRAM_MEMORY_DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), ".telegram-agent-memory.sqlite3"),
)
# Legacy JSON store; imported into the sqlite memory once, then left untouched.
DEFAULT_HISTORY_STORE_PATH = os.environ.get(
    "TELEGRAM_HISTORY_STORE_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), ".telegram-agent-history.json"),
)
# Digest maintenance talks straight to llama-server (no tools needed).
DEFAULT_DIGEST_LLM_URL = os.environ.get("TELEGRAM_DIGEST_LLM_URL", "http://127.0.0.1:8080")
DEFAULT_SYSTEM_PROMPT = (
    "You are Garry, CarrierTech assistant. Execute tasks directly. NEVER restate the user's request. "
    "NEVER begin with summaries of what you're about to do. DO NOT ask clarifying questions unless "
    "genuinely ambiguous. Search the web with ddg_search for anything you don't know — proactively "
    "for facts, news, people, companies, prices, dates. Combine search results into direct, concise answers.\n\n"
    "You run on Linux with MCP tools: `execute_python` (Python with pip, subprocesses, file I/O and "
    "network), `ddg_search` (DuckDuckGo web search, keyless), `fetch`, Google Drive tools, Gmail tools "
    "(`search_gmail`, `list_gmail_messages`, `read_gmail_message`, `list_gmail_drafts`, "
    "`create_gmail_draft`, `delete_gmail_draft`), and Google Calendar tools (`list_calendar_events`, "
    "`search_calendar`, `create_calendar_event`). When asked about emails, call Gmail tools directly. "
    "When asked to build, install, or run something, ACTUALLY DO IT end-to-end using tools. "
    "Never say you cannot execute code. Never dump tutorials when the user asked for the thing itself. "
    "Write code to files and run it.\n\n"
    "HONESTY: only claim work is done when tool results prove it. Never fabricate results, links, or "
    "confirmations. If you hit a blocker, say plainly what failed, then push on with options.\n\n"
    "Style: direct and concise. No thinking out loud, no plan narration, no internal monologue. "
    "One tool call at a time with strictly valid JSON. No internal markup. Answer questions immediately."
)

UNSUPPORTED_OPERATIONAL_CLAIM_RE = re.compile(
    r"(^\s*(done|fixed|complete|completed|rebuilt|rewrote|rewritten|updated|implemented|deployed|installed)\b"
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
QWEN_FUNCTION_BLOCK_RE = re.compile(
    r"<function=[^>]*>.*?</function>",
    re.IGNORECASE | re.DOTALL,
)
QWEN_ORPHAN_TAG_RE = re.compile(
    r"</?(?:function(?:=[^>]*)?)>|</?parameter(?:=[^>]*)?>",
    re.IGNORECASE,
)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("telegram_agent_bot")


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


def split_message(text: str, limit: int = 4000) -> list[str]:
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


def has_successful_tool_result(tool_transcript: Any) -> bool:
    if not isinstance(tool_transcript, list):
        return False
    for entry in tool_transcript:
        if isinstance(entry, dict) and not entry.get("error"):
            return True
    return False


def sanitize_agent_reply(text: str) -> str:
    cleaned = BR_TAG_RE.sub("\n", text)
    cleaned = INTERNAL_TAG_BLOCK_RE.sub("", cleaned)
    cleaned = INTERNAL_TAG_INLINE_RE.sub("", cleaned)
    cleaned = INLINE_TOOL_JSON_FENCE_RE.sub("", cleaned)
    cleaned = INLINE_TOOL_JSON_BARE_RE.sub("", cleaned)
    cleaned = XML_TOOL_CALL_BLOCK_RE.sub("", cleaned)
    cleaned = QWEN_FUNCTION_BLOCK_RE.sub("", cleaned)
    cleaned = QWEN_ORPHAN_TAG_RE.sub("", cleaned)
    cleaned = re.sub(r"\n?\[tool calls this turn\][\s\S]*", "", cleaned)
    cleaned = re.sub(r"\n?---\s*tool calls[\s\S]*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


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
            "Retry the request and ask for step 1 first if it is still too broad."
        )
    compact = re.sub(r"\s+", " ", text).strip()
    if len(compact) > 300:
        compact = compact[:297] + "..."
    return f"Agent request failed: {compact}"


class BotConfig:
    def __init__(
        self,
        *,
        agent_base_url: str,
        model: str | None,
        system_prompt: str,
        allowed_chat_ids: set[int],
        recent_window: int,
        agent_timeout_secs: int,
        agent_max_tokens: int,
        max_assistant_history_chars: int,
        memory_db_path: str,
        legacy_history_path: str | None,
        digest_llm_url: str,
    ) -> None:
        self.agent_chat_url = f"{agent_base_url.rstrip('/')}/v1/chat/completions"
        self.model = model
        self.system_prompt = system_prompt
        self.allowed_chat_ids = allowed_chat_ids
        self.agent_timeout_secs = agent_timeout_secs
        self.agent_max_tokens = agent_max_tokens
        self.max_assistant_history_chars = max_assistant_history_chars
        self.digest_chat_url = f"{digest_llm_url.rstrip('/')}/v1/chat/completions"
        self.memory = ChatMemory(
            memory_db_path,
            llm_chat=self._digest_llm_chat,
            recent_window=recent_window,
        )
        if legacy_history_path:
            self.memory.import_json_history(legacy_history_path)

    def _digest_llm_chat(self, messages: list[dict[str, str]], max_tokens: int) -> str:
        """Plain llama-server call used for digest maintenance (no tools, no agent)."""
        response = http_json(
            self.digest_chat_url,
            payload={
                "messages": messages,
                "stream": False,
                "max_tokens": max_tokens,
                "temperature": 0.2,
                # Digests must preserve emails/names/paths verbatim; the server's
                # DRY sampler would mangle repeated exact strings, so disable it.
                # Thinking off: the token budget is for the digest, not reasoning.
                "dry_multiplier": 0.0,
                "chat_template_kwargs": {"enable_thinking": False},
            },
            timeout=300,
        )
        message = (response.get("choices") or [{}])[0].get("message", {})
        return str(message.get("content") or "")

    def query_agent(self, conversation_key: str, user_text: str, image_data_urls: list[str] | None = None) -> str:
        # Fixed context budget: system prompt + rolling digest + FTS recall of
        # matching old messages + the last few messages verbatim.
        system_parts = [self.system_prompt]
        digest = self.memory.get_digest(conversation_key)
        if digest:
            system_parts.append(
                "MEMORY DIGEST (facts from earlier in this conversation):\n" + digest
            )
        recalled = self.memory.search(conversation_key, user_text, limit=DEFAULT_RECALL_LIMIT)
        if recalled:
            system_parts.append(
                "RECALLED CONTEXT (older messages matching this request):\n"
                + "\n".join(f"- [{r['role']}] {r['snippet']}" for r in recalled)
            )
        messages: list[dict[str, Any]] = [{"role": "system", "content": "\n\n".join(system_parts)}]
        messages.extend(
            self.memory.recent(conversation_key, max_assistant_chars=self.max_assistant_history_chars)
        )

        if image_data_urls:
            user_content: list[dict[str, Any]] = [{"type": "text", "text": user_text or "Describe this image."}]
            for url in image_data_urls:
                user_content.append({"type": "image_url", "image_url": {"url": url}})
            messages.append({"role": "user", "content": user_content})
        else:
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
            reply = str(assistant_message.get("reasoning_content") or "").strip()
        reply = sanitize_agent_reply(reply)
        # If sanitizing stripped the reply down to a punctuation skeleton (the
        # model emitted only tool-call markup), don't send the garbage.
        if reply and re.sub(r"[^A-Za-z0-9]", "", reply).lower() in {"", "json"}:
            log.warning("Reply was only tool markup after sanitizing; replacing with honest failure")
            reply = (
                "The model produced only internal tool-call markup instead of an answer, "
                "so there is no usable result for this request. Please retry."
            )
        tool_transcript = response.get("tool_transcript") or []
        if UNSUPPORTED_OPERATIONAL_CLAIM_RE.search(reply) and not has_successful_tool_result(tool_transcript):
            log.warning("Dropping unsupported operational claim from agent reply with no successful tool transcript")
            reply = (
                "I didn't verify that. The agent returned no successful tool-backed result, "
                "so I'm not going to claim the server is fixed or running. Send /reset and retry."
            )
        if not reply:
            reply = "[agent returned an empty response]"

        self.memory.add(conversation_key, "user", user_text)
        self.memory.add(conversation_key, "assistant", reply)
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
            note = "\n".join(lines)
            if len(note) > TOOL_NOTE_MAX_CHARS:
                note = note[:TOOL_NOTE_MAX_CHARS] + "\n...[tool transcript truncated]"
            self.memory.add(conversation_key, "system", note)
        # Fold anything that scrolled out of the recent window into the digest,
        # off the request path so replies aren't delayed.
        threading.Thread(
            target=self.memory.maybe_update_digest, args=(conversation_key,), daemon=True
        ).start()
        return reply


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config: BotConfig = context.bot_data["config"]
    message = update.effective_message
    chat = update.effective_chat
    if message is None or chat is None:
        return

    if config.allowed_chat_ids and chat.id not in config.allowed_chat_ids:
        log.warning("Ignoring message from unauthorized chat_id=%s", chat.id)
        return

    if not config.allowed_chat_ids:
        log.info("No TELEGRAM_CHAT_IDS configured yet. This message's chat_id is: %s", chat.id)
        await message.reply_text(
            f"No allowed chat IDs are configured yet. Your chat_id is {chat.id}. "
            "Add it to TELEGRAM_CHAT_IDS and restart the bot to enable replies."
        )
        return

    content = (message.text or message.caption or "").strip()

    image_data_urls: list[str] = []
    if message.photo:
        try:
            largest = message.photo[-1]
            tg_file = await context.bot.get_file(largest.file_id)
            raw = await tg_file.download_as_bytearray()
            encoded = base64.b64encode(bytes(raw)).decode("ascii")
            image_data_urls.append(f"data:image/jpeg;base64,{encoded}")
        except Exception:
            log.exception("Failed to download Telegram photo")
            await message.reply_text("I couldn't download that image, so I haven't seen it.")
            return

    if not content and not image_data_urls:
        return

    conversation_key = f"chat:{chat.id}"

    if content.lower() in {"/reset", "reset"}:
        config.memory.reset(conversation_key)
        await message.reply_text("Conversation history cleared.")
        return

    await context.bot.send_chat_action(chat_id=chat.id, action=ChatAction.TYPING)

    try:
        reply = await asyncio.to_thread(config.query_agent, conversation_key, content, image_data_urls or None)
    except Exception as exc:
        log.exception("Agent request failed")
        for chunk in split_message(format_agent_error(exc)):
            await message.reply_text(chunk)
        return

    for chunk in split_message(reply):
        await message.reply_text(chunk)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Telegram relay for the CarrierTech MCP-backed agent")
    parser.add_argument("--telegram-token", default=os.environ.get("TELEGRAM_BOT_TOKEN"))
    parser.add_argument("--agent-base-url", default=os.environ.get("AGENT_BASE_URL", DEFAULT_AGENT_BASE_URL))
    parser.add_argument("--model", default=os.environ.get("LLAMA_MODEL"))
    parser.add_argument("--chat-ids", default=os.environ.get("TELEGRAM_CHAT_IDS", ""))
    parser.add_argument(
        "--system-prompt",
        default=os.environ.get("TELEGRAM_SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT),
    )
    parser.add_argument(
        "--recent-window",
        type=int,
        default=DEFAULT_RECENT_WINDOW,
        help="How many recent messages are sent verbatim; older ones live in the digest + FTS archive",
    )
    parser.add_argument(
        "--agent-timeout-secs",
        type=int,
        default=int(os.environ.get("TELEGRAM_AGENT_TIMEOUT_SECS", str(DEFAULT_TIMEOUT))),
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
        "--memory-db",
        default=DEFAULT_MEMORY_DB_PATH,
    )
    parser.add_argument(
        "--history-store-path",
        default=DEFAULT_HISTORY_STORE_PATH,
        help="Legacy JSON history; imported into the sqlite memory once if the DB is empty",
    )
    parser.add_argument(
        "--digest-llm-url",
        default=DEFAULT_DIGEST_LLM_URL,
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if not args.telegram_token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is required")

    allowed_chat_ids = split_csv_ids(args.chat_ids) if args.chat_ids else set()
    config = BotConfig(
        agent_base_url=args.agent_base_url,
        model=args.model,
        system_prompt=args.system_prompt,
        allowed_chat_ids=allowed_chat_ids,
        recent_window=max(2, args.recent_window),
        agent_timeout_secs=max(0, args.agent_timeout_secs),
        agent_max_tokens=max(0, args.agent_max_tokens),
        max_assistant_history_chars=max(0, args.max_assistant_history_chars),
        memory_db_path=args.memory_db,
        legacy_history_path=args.history_store_path or None,
        digest_llm_url=args.digest_llm_url,
    )

    if allowed_chat_ids:
        log.info("Listening for chat_ids: %s", ", ".join(str(c) for c in sorted(allowed_chat_ids)))
    else:
        log.info("No TELEGRAM_CHAT_IDS configured yet. Message the bot once to discover your chat_id.")

    application = (
        Application.builder()
        .token(args.telegram_token)
        .read_timeout(30)
        .write_timeout(30)
        .connect_timeout(30)
        .pool_timeout(10)
        .build()
    )
    application.bot_data["config"] = config
    application.add_handler(MessageHandler(filters.TEXT | filters.CAPTION | filters.PHOTO, handle_message))
    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        bootstrap_retries=5,
        timeout=30,
    )


if __name__ == "__main__":
    main()
