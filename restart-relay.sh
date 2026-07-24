#!/usr/bin/env bash
# Hot-restart only carriertech_agent.py and telegram_agent_bot.py.
# Does NOT touch llama-server/vLLM or the other MCP servers.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Load .env for TELEGRAM_BOT_TOKEN etc.
if [[ -f "$ROOT_DIR/.env" ]]; then
    set -a
    source "$ROOT_DIR/.env"
    set +a
fi

# Load .env2 for TELEGRAM2_* (bot #2)
if [[ -f "$ROOT_DIR/.env2" ]]; then
    set -a
    source "$ROOT_DIR/.env2"
    set +a
fi

# vLLM has no /props endpoint; pin the context window so the agent does not
# clamp output to the 256-token floor (matches start-vllm.sh --max-model-len).
export CARRIERTECH_CONTEXT_TOKENS=64000

AGENT_PORT="${AGENT_PORT:-8905}"
GOOGLE_MCP_PORT="${GOOGLE_MCP_PORT:-8907}"
# vLLM serves the OpenAI API on 8000 (was llama.cpp on 8080)
LLAMA_PORT="${LLAMA_PORT:-8000}"
BRAVE_PORT="${BRAVE_PORT:-8899}"
FETCH_PORT="${FETCH_PORT:-8902}"
DRIVE_PORT="${DRIVE_PORT:-8901}"
PYTHON_EXEC_PORT="${PYTHON_EXEC_PORT:-8904}"
RAG_PORT="${RAG_PORT:-8906}"

restart_component() {
    local name="$1" cmd="$2"
    # Kill existing
    pids=$(pgrep -f "$name" 2>/dev/null || true)
    if [[ -n "$pids" ]]; then
        echo "Stopping $name (pids: $(echo $pids | tr '\n' ' '))"
        echo "$pids" | xargs kill 2>/dev/null || true
        sleep 1
        # Force-kill stragglers
        pgrep -f "$name" 2>/dev/null | xargs kill -9 2>/dev/null || true
    fi
}

restart_component "google_mcp.py" "google_mcp"
restart_component "carriertech_agent.py" "carriertech_agent"
restart_component "telegram_agent_bot.py" "telegram_agent_bot"

# Start Google MCP (Gmail+Calendar)
CRED=$(find "$ROOT_DIR" -maxdepth 1 -name 'client_secret_*.json' ! -name '*.keys.json' 2>/dev/null | head -1)
if [[ -n "$CRED" ]] && [[ -f "$CRED" ]]; then
    /usr/bin/python "$ROOT_DIR/google_mcp.py" \
        --host 0.0.0.0 \
        --port "$GOOGLE_MCP_PORT" \
        --credentials "$CRED" \
        >"$ROOT_DIR/.google-mcp.log" 2>&1 &
    sleep 2
fi

# Start agent
/usr/bin/python "$ROOT_DIR/carriertech_agent.py" \
    --host 0.0.0.0 \
    --port "$AGENT_PORT" \
    --llama-base-url "http://127.0.0.1:$LLAMA_PORT" \
    >"$ROOT_DIR/.carriertech-agent.log" 2>&1 &
sleep 3

# Wait for agent health
for i in $(seq 1 30); do
    if curl -fsS "http://127.0.0.1:$AGENT_PORT/health" >/dev/null 2>&1; then
        break
    fi
    sleep 0.5
done

# Re-register local MCP servers with the agent (registrations are in-memory and
# lost on agent restart). Best-effort: skip any server that isn't up.
for port in "$BRAVE_PORT" "$FETCH_PORT" "$DRIVE_PORT" "$PYTHON_EXEC_PORT" "$RAG_PORT" "$GOOGLE_MCP_PORT"; do
    curl -sfS -m 5 -X POST "http://127.0.0.1:$AGENT_PORT/register-mcp" \
        -H 'Content-Type: application/json' \
        -d "{\"url\":\"http://127.0.0.1:$port/mcp\"}" >/dev/null 2>&1 || true
done

# Start telegram bot
if [[ -n "${TELEGRAM_BOT_TOKEN:-}" ]]; then
    "$ROOT_DIR/.venv/bin/python" "$ROOT_DIR/telegram_agent_bot.py" \
        --agent-base-url "http://127.0.0.1:$AGENT_PORT" \
        >"$ROOT_DIR/.telegram-agent-bot.log" 2>&1 &
fi

# Start telegram bot #2 (separate memory DB; needs TELEGRAM2_BOT_TOKEN from .env2)
if [[ -n "${TELEGRAM2_BOT_TOKEN:-}" ]]; then
    "$ROOT_DIR/.venv/bin/python" "$ROOT_DIR/telegram_agent_bot.py" \
        --telegram-token "$TELEGRAM2_BOT_TOKEN" \
        --agent-base-url "http://127.0.0.1:$AGENT_PORT" \
        --chat-ids "${TELEGRAM2_CHAT_IDS:-}" \
        --memory-db "$ROOT_DIR/.telegram-agent-memory2.sqlite3" \
        --digest-llm-url "http://127.0.0.1:$LLAMA_PORT" \
        --agent-max-tokens "${TELEGRAM_AGENT_MAX_TOKENS:-8192}" \
        >"$ROOT_DIR/.telegram-agent-bot2.log" 2>&1 &
fi

echo "Agent + Telegram bots (+ Google MCP) restarted."
