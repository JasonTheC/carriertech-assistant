#!/usr/bin/env bash
# Hot-restart only carriertech_agent.py and telegram_agent_bot.py.
# Does NOT touch llama-server or MCP servers.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Load .env for TELEGRAM_BOT_TOKEN etc.
if [[ -f "$ROOT_DIR/.env" ]]; then
    set -a
    source "$ROOT_DIR/.env"
    set +a
fi

AGENT_PORT="${AGENT_PORT:-8905}"
GOOGLE_MCP_PORT="${GOOGLE_MCP_PORT:-8907}"
LLAMA_PORT="${LLAMA_PORT:-8080}"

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

# Register Google MCP with the agent (in case it wasn't passed via env)
if [[ -n "$CRED" ]] && [[ -f "$CRED" ]]; then
    curl -sfS -X POST "http://127.0.0.1:$AGENT_PORT/register-mcp" \
        -H 'Content-Type: application/json' \
        -d "{\"url\":\"http://127.0.0.1:$GOOGLE_MCP_PORT/mcp\"}" >/dev/null 2>&1 || true
fi

# Start telegram bot
if [[ -n "${TELEGRAM_BOT_TOKEN:-}" ]]; then
    "$ROOT_DIR/.venv/bin/python" "$ROOT_DIR/telegram_agent_bot.py" \
        --agent-base-url "http://127.0.0.1:$AGENT_PORT" \
        >"$ROOT_DIR/.telegram-agent-bot.log" 2>&1 &
fi

echo "Agent + Telegram bot (+ Google MCP) restarted."
