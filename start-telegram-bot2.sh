#!/usr/bin/env bash
# Start a second Telegram bot that shares the same agent/LLM stack.
# Usage: Set env vars below or in a .env file, then run this script.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ── Auto-load .env if present ──
if [[ -f "$ROOT_DIR/.env2" ]]; then
    set -a
    source "$ROOT_DIR/.env2"
    set +a
fi

AGENT_PORT="${AGENT_PORT:-8905}"
# vLLM serves the OpenAI API on 8000 (see start-vllm.sh). Override via .env2 if needed.
LLAMA_PORT="${LLAMA_PORT:-8000}"

if [[ -z "${TELEGRAM2_BOT_TOKEN:-}" ]]; then
    echo "Error: Set TELEGRAM2_BOT_TOKEN (env var or ${ROOT_DIR}/.env2)" >&2
    exit 1
fi

if [[ -z "${TELEGRAM2_CHAT_IDS:-}" ]]; then
    echo "Warning: TELEGRAM2_CHAT_IDS not set. The bot will tell you your chat_id on first message."
fi

# Separate memory DB so bot 2 has its own conversation history
MEMORY2_DB="$ROOT_DIR/.telegram-agent-memory2.sqlite3"

echo "Starting Telegram Bot #2..."

"$ROOT_DIR/.venv/bin/python" "$ROOT_DIR/telegram_agent_bot.py" \
    --telegram-token "$TELEGRAM2_BOT_TOKEN" \
    --agent-base-url "http://127.0.0.1:$AGENT_PORT" \
    --chat-ids "${TELEGRAM2_CHAT_IDS:-}" \
    --memory-db "$MEMORY2_DB" \
    --digest-llm-url "http://127.0.0.1:$LLAMA_PORT" \
    --agent-max-tokens "${TELEGRAM_AGENT_MAX_TOKENS:-8192}" \
    >"$ROOT_DIR/.telegram-agent-bot2.log" 2>&1 &

BOT_PID=$!
echo "Telegram Bot #2 started (PID $BOT_PID). Logs: $ROOT_DIR/.telegram-agent-bot2.log"

# Keep script alive to support Ctrl+C cleanup
trap "kill $BOT_PID 2>/dev/null; echo 'Bot #2 stopped'; exit" INT TERM
wait $BOT_PID