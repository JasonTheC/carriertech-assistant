#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Auto-load .env if present
if [[ -f "$ROOT_DIR/.env" ]]; then
    set -a
    # shellcheck source=/dev/null
    source "$ROOT_DIR/.env"
    set +a
fi

# vLLM has no /props endpoint; pin the context window so the agent does not
# clamp output to the 256-token floor (matches start-vllm.sh --max-model-len).
export CARRIERTECH_CONTEXT_TOKENS=64000

LLAMA_PORT="${LLAMA_PORT:-8000}" # vLLM on 8000 (was llama.cpp on 8080)
BRAVE_PORT="${BRAVE_PORT:-8899}"
DDG_SEARCH_PORT="${DDG_SEARCH_PORT:-8908}"
FETCH_PORT="${FETCH_PORT:-8902}"
DRIVE_PORT="${DRIVE_PORT:-8901}"
DRIVE_BACKEND_PORT="${DRIVE_BACKEND_PORT:-8903}"
PYTHON_EXEC_PORT="${PYTHON_EXEC_PORT:-8904}"
AGENT_PORT="${AGENT_PORT:-8905}"
GOOGLE_MCP_PORT="${GOOGLE_MCP_PORT:-8907}"
RAG_PORT="${RAG_PORT:-8906}"
SUMMARY_POLL_INTERVAL="${SUMMARY_POLL_INTERVAL:-900}"
DRIVE_MCP_RUNNING=false
declare -a MCP_URLS=()

# ── PID tracking ──────────────────────────────────────────────
declare -a CHILD_PIDS=()

track_pid() {
    CHILD_PIDS+=("$1")
}

register_mcp() {
    MCP_URLS+=("$1")
}

cleanup() {
    local exit_code=$?
    trap - EXIT INT TERM
    # Walk the list in reverse so dependents stop before their backends
    for (( i=${#CHILD_PIDS[@]}-1; i>=0; i-- )); do
        local pid="${CHILD_PIDS[$i]}"
        if kill -0 "$pid" 2>/dev/null; then
            kill "$pid" 2>/dev/null || true
        fi
    done
    # Give processes a moment, then force-kill stragglers
    sleep 0.5
    for pid in "${CHILD_PIDS[@]}"; do
        if kill -0 "$pid" 2>/dev/null; then
            kill -9 "$pid" 2>/dev/null || true
        fi
    done
    exit "$exit_code"
}

require_cmd() {
    if ! command -v "$1" >/dev/null 2>&1; then
        echo "Missing required command: $1" >&2
        exit 1
    fi
}

wait_for_port() {
    local port=$1
    local name=$2
    for _ in $(seq 1 120); do
        if command -v ss >/dev/null 2>&1 && ss -ltn | awk '{print $4}' | grep -Eq "(^|:)$port$"; then
            return 0
        fi
        sleep 0.25
    done
    echo "$name failed to start on port $port" >&2
    exit 1
}

wait_for_http_endpoint() {
    local url=$1
    local name=$2
    local method="${3:-OPTIONS}"
    for _ in $(seq 1 120); do
        if curl -fsS -X "$method" "$url" >/dev/null 2>&1; then
            return 0
        fi
        sleep 0.25
    done
    echo "$name failed to respond at $url" >&2
    exit 1
}

wait_for_process_start() {
    local pid=$1
    local name=$2
    sleep 1
    if ! kill -0 "$pid" 2>/dev/null; then
        echo "$name exited during startup; check its log file" >&2
        exit 1
    fi
}

start_brave() {
 

    BRAVE_API_KEY=BSA779JRR0BHMoQ3Hl8eWIx5ZdGlA0F npx -y supergateway \
        --stdio "npx -y @modelcontextprotocol/server-brave-search" \
        --outputTransport streamableHttp \
        --streamableHttpPath /mcp \
        --host 0.0.0.0 \
        --port "$BRAVE_PORT" \
        --cors \
        >"$ROOT_DIR/.brave-mcp.log" 2>&1 &
    track_pid $!
    wait_for_port "$BRAVE_PORT" "Brave MCP"
    wait_for_http_endpoint "http://127.0.0.1:$BRAVE_PORT/mcp" "Brave MCP"
    register_mcp "http://127.0.0.1:$BRAVE_PORT/mcp"
    echo "Brave MCP: http://127.0.0.1:$BRAVE_PORT/mcp"
}

start_ddg_search() {
    # Keyless DuckDuckGo web search (no API key / quota). /usr/bin/python has the
    # ddgs library installed; it speaks native MCP JSON-RPC (see web_search_mcp.py).
    /usr/bin/python "$ROOT_DIR/web_search_mcp.py" \
        --host 0.0.0.0 \
        --port "$DDG_SEARCH_PORT" \
        >"$ROOT_DIR/.web-search-mcp.log" 2>&1 &
    track_pid $!
    wait_for_port "$DDG_SEARCH_PORT" "Web Search (DuckDuckGo) MCP"
    wait_for_http_endpoint "http://127.0.0.1:$DDG_SEARCH_PORT/mcp" "Web Search (DuckDuckGo) MCP"
    register_mcp "http://127.0.0.1:$DDG_SEARCH_PORT/mcp"
    echo "Web Search (DuckDuckGo) MCP: http://127.0.0.1:$DDG_SEARCH_PORT/mcp (ddg_search tool)"
}

start_fetch() {
    # Pre-warm npx cache so supergateway can spawn it quickly
    npx -y mcp-fetch-server 2>/dev/null &
    local warmup_pid=$!
    sleep 2
    kill "$warmup_pid" 2>/dev/null || true

    npx -y supergateway \
        --stdio "npx -y mcp-fetch-server" \
        --outputTransport streamableHttp \
        --streamableHttpPath /mcp \
        --host 0.0.0.0 \
        --port "$FETCH_PORT" \
        --cors \
        >"$ROOT_DIR/.fetch-mcp.log" 2>&1 &
    track_pid $!
    wait_for_port "$FETCH_PORT" "Fetch MCP"
    wait_for_http_endpoint "http://127.0.0.1:$FETCH_PORT/mcp" "Fetch MCP"
    register_mcp "http://127.0.0.1:$FETCH_PORT/mcp"
    echo "Fetch MCP: http://127.0.0.1:$FETCH_PORT/mcp"
}

start_drive() {
    if [[ -z "${GOOGLE_DRIVE_OAUTH_CREDENTIALS:-}" ]] && [[ ! -f "$HOME/.config/google-drive-mcp/gcp-oauth.keys.json" ]]; then
        echo "Skipping Google Drive MCP: set GOOGLE_DRIVE_OAUTH_CREDENTIALS or place credentials at ~/.config/google-drive-mcp/gcp-oauth.keys.json"
        return
    fi

    npx -y @piotr-agier/google-drive-mcp start \
        --transport http \
        --host 0.0.0.0 \
        --port "$DRIVE_BACKEND_PORT" \
        >"$ROOT_DIR/.google-drive-mcp.log" 2>&1 &
    track_pid $!
    wait_for_port "$DRIVE_BACKEND_PORT" "Google Drive MCP backend"

    /usr/bin/python "$ROOT_DIR/mcp_cors_proxy.py" \
        --listen-host 0.0.0.0 \
        --listen-port "$DRIVE_PORT" \
        --upstream "http://0.0.0.0:$DRIVE_BACKEND_PORT/mcp" \
        >"$ROOT_DIR/.google-drive-mcp-proxy.log" 2>&1 &
    track_pid $!
    wait_for_port "$DRIVE_PORT" "Google Drive MCP proxy"
    wait_for_http_endpoint "http://127.0.0.1:$DRIVE_PORT/mcp" "Google Drive MCP proxy"
    register_mcp "http://127.0.0.1:$DRIVE_PORT/mcp"
    echo "Google Drive MCP: http://127.0.0.1:$DRIVE_PORT/mcp"
    DRIVE_MCP_RUNNING=true
}

start_drive_summary() {
    if [[ -z "${GDRIVE_FOLDER_ID:-}" ]] && [[ -z "${GDRIVE_QUERY:-}" ]]; then
        echo "Skipping Drive summary service: set GDRIVE_FOLDER_ID or GDRIVE_QUERY to enable it"
        return
    fi

    local cmd=(
        /usr/bin/python "$ROOT_DIR/gdrive_summary_service.py"
        --mcp-url "http://0.0.0.0:$DRIVE_PORT/mcp"
        --llama-url "http://0.0.0.0:$LLAMA_PORT/v1/chat/completions"
        --model "${LLAMA_MODEL:-gemma-4-31B-it-Q4_K_M.gguf}"
        --watch
        --poll-interval "$SUMMARY_POLL_INTERVAL"
    )

    if [[ -n "${GDRIVE_FOLDER_ID:-}" ]]; then
        cmd+=(--folder-id "$GDRIVE_FOLDER_ID")
    fi

    if [[ -n "${GDRIVE_QUERY:-}" ]]; then
        cmd+=(--query "$GDRIVE_QUERY")
    fi

    if [[ "${GDRIVE_QUERY_RAW:-}" =~ ^(1|true|yes|on)$ ]]; then
        cmd+=(--raw-query)
    fi

    "${cmd[@]}" >"$ROOT_DIR/.gdrive-summary.log" 2>&1 &
    track_pid $!
    echo "Drive summary service: writing logs to $ROOT_DIR/.gdrive-summary.log"
}

start_python_exec() {
    /usr/bin/python "$ROOT_DIR/python_exec_mcp.py" \
        --host 0.0.0.0 \
        --port "$PYTHON_EXEC_PORT" \
        >"$ROOT_DIR/.python-exec-mcp.log" 2>&1 &
    track_pid $!
    wait_for_port "$PYTHON_EXEC_PORT" "Python Exec MCP"
    wait_for_http_endpoint "http://127.0.0.1:$PYTHON_EXEC_PORT/mcp" "Python Exec MCP"
    register_mcp "http://127.0.0.1:$PYTHON_EXEC_PORT/mcp"
    echo "Python Exec MCP: http://127.0.0.1:$PYTHON_EXEC_PORT/mcp"
}

start_google_mcp() {
    local cred_path="${GOOGLE_CREDENTIALS_PATH:-}"
    if [[ -z "$cred_path" ]]; then
        # Auto-detect client_secret JSON in workspace
        cred_path=$(find "$ROOT_DIR" -maxdepth 1 -name 'client_secret_*.json' ! -name '*.keys.json' | head -1)
    fi
    if [[ -z "$cred_path" ]] || [[ ! -f "$cred_path" ]]; then
        echo "Skipping Google MCP (Gmail+Calendar): set GOOGLE_CREDENTIALS_PATH or place client_secret_*.json in $ROOT_DIR"
        return
    fi

    "$ROOT_DIR/.venv/bin/python" "$ROOT_DIR/google_mcp.py" \
        --host 0.0.0.0 \
        --port "$GOOGLE_MCP_PORT" \
        --credentials "$cred_path" \
        >"$ROOT_DIR/.google-mcp.log" 2>&1 &
    track_pid $!
    wait_for_port "$GOOGLE_MCP_PORT" "Google MCP"
    wait_for_http_endpoint "http://127.0.0.1:$GOOGLE_MCP_PORT/health" "Google MCP" GET
    register_mcp "http://127.0.0.1:$GOOGLE_MCP_PORT/mcp"
    echo "Google MCP (Gmail+Calendar): http://127.0.0.1:$GOOGLE_MCP_PORT/mcp"
}

start_rag() {
    local rag_dir="$ROOT_DIR/workspace/carriertech_rag"
    local venv_py="$ROOT_DIR/workspace/rag_venv/bin/python"
    if [[ ! -x "$venv_py" ]]; then
        echo "Skipping RAG MCP: rag_venv python not found at $venv_py"
        return
    fi
    if [[ ! -d "$rag_dir/data/chroma_db" ]]; then
        echo "Skipping RAG MCP: no indexed ChromaDB at $rag_dir/data/chroma_db"
        return
    fi

    "$venv_py" "$ROOT_DIR/rag_mcp.py" \
        --host 0.0.0.0 \
        --port "$RAG_PORT" \
        >"$ROOT_DIR/.rag-mcp.log" 2>&1 &
    track_pid $!
    # Best-effort readiness: RAG is OPTIONAL, so never fail the whole stack if it
    # is slow or broken. The pipeline loads on the first query, so the port comes
    # up quickly; if it never does, we just continue without the rag_query tool.
    for _ in $(seq 1 120); do
        if ss -ltn 2>/dev/null | awk '{print $4}' | grep -Eq "(^|:)$RAG_PORT$"; then
            register_mcp "http://127.0.0.1:$RAG_PORT/mcp"
            echo "RAG MCP: http://127.0.0.1:$RAG_PORT/mcp (rag_query tool)"
            return
        fi
        sleep 0.5
    done
    echo "RAG MCP did not come up on $RAG_PORT (continuing without RAG); see $ROOT_DIR/.rag-mcp.log"
}

start_agent() {
    /usr/bin/python "$ROOT_DIR/carriertech_agent.py" \
        --host 0.0.0.0 \
        --port "$AGENT_PORT" \
        --llama-base-url "http://127.0.0.1:$LLAMA_PORT" \
        >"$ROOT_DIR/.carriertech-agent.log" 2>&1 &
    track_pid $!
    wait_for_port "$AGENT_PORT" "CarrierTech agent"
    wait_for_http_endpoint "http://127.0.0.1:$AGENT_PORT/health" "CarrierTech agent" GET
    echo "CarrierTech agent: http://127.0.0.1:$AGENT_PORT"
}

start_discord_bot() {
    if [[ -z "${DISCORD_TOKEN:-}" ]]; then
        echo "Skipping Discord bot: set DISCORD_TOKEN to enable it"
        return
    fi

    "$ROOT_DIR/.venv/bin/python" "$ROOT_DIR/discord_agent_bot.py" \
        --agent-base-url "http://127.0.0.1:$AGENT_PORT" \
        >"$ROOT_DIR/.discord-agent-bot.log" 2>&1 &
    track_pid $!
    wait_for_process_start "$!" "Discord bot"
    echo "Discord bot: writing logs to $ROOT_DIR/.discord-agent-bot.log"
}

start_telegram_bot() {
    if [[ -z "${TELEGRAM_BOT_TOKEN:-}" ]]; then
        echo "Skipping Telegram bot: set TELEGRAM_BOT_TOKEN to enable it"
        return
    fi

    "$ROOT_DIR/.venv/bin/python" "$ROOT_DIR/telegram_agent_bot.py" \
        --telegram-token "$TELEGRAM_BOT_TOKEN" \
        --agent-base-url "http://127.0.0.1:$AGENT_PORT" \
        >"$ROOT_DIR/.telegram-agent-bot.log" 2>&1 &
    track_pid $!
    wait_for_process_start "$!" "Telegram bot"
    echo "Telegram bot: writing logs to $ROOT_DIR/.telegram-agent-bot.log"
}

trap cleanup INT TERM

# Kill any orphaned processes from previous runs that are still squatting our
# ports. Covers every managed port (incl. 8903/8907 which previously slipped
# through and crashed the whole stack on restart), kills ALL pids per port, and
# escalates to SIGKILL so the port is guaranteed free before we (re)bind it.
free_port() {
    local port=$1
    local pids
    pids=$(ss -tlnp 2>/dev/null | awk -v p=":$port" '$4 ~ p"$" {while (match($0, /pid=([0-9]+)/, m)) {print m[1]; $0=substr($0, RSTART+RLENGTH)}}' | sort -u)
    [[ -z "$pids" ]] && return 0
    echo "Freeing port $port: killing stale pid(s) $pids"
    # shellcheck disable=SC2086
    kill $pids 2>/dev/null || true
    for _ in $(seq 1 20); do
        ss -tln 2>/dev/null | awk '{print $4}' | grep -Eq "(^|:)$port\$" || return 0
        sleep 0.25
    done
    # Still held -- force it.
    pids=$(ss -tlnp 2>/dev/null | awk -v p=":$port" '$4 ~ p"$" {while (match($0, /pid=([0-9]+)/, m)) {print m[1]; $0=substr($0, RSTART+RLENGTH)}}' | sort -u)
    # shellcheck disable=SC2086
    [[ -n "$pids" ]] && { echo "Force-killing pid(s) $pids on port $port"; kill -9 $pids 2>/dev/null || true; }
}

for port in "$BRAVE_PORT" "$DDG_SEARCH_PORT" "$FETCH_PORT" "$DRIVE_PORT" "$DRIVE_BACKEND_PORT" "$PYTHON_EXEC_PORT" "$AGENT_PORT" "$GOOGLE_MCP_PORT" "$RAG_PORT"; do
    free_port "$port"
done
sleep 0.5

require_cmd npx
require_cmd curl

start_fetch
start_brave
start_ddg_search
start_drive
  start_python_exec
start_google_mcp
start_rag
start_drive_summary

if [[ ${#MCP_URLS[@]} -gt 0 ]]; then
    export MCP_SERVER_URLS
    MCP_SERVER_URLS=$(printf '%s,' "${MCP_URLS[@]}")
    MCP_SERVER_URLS="${MCP_SERVER_URLS%,}"
    echo "MCP servers loaded: $MCP_SERVER_URLS"
fi

start_agent
start_discord_bot
start_telegram_bot

echo "External llama-server target: http://127.0.0.1:$LLAMA_PORT"
echo "Agent endpoint: http://127.0.0.1:$AGENT_PORT/v1/chat/completions"
echo "Child PIDs: ${CHILD_PIDS[*]}"

# When run from a tool, the shell exits immediately and kills tracked children.
# Detect no-stdin or background execution and disown to let them live.
if [[ -z "${TTY:-}" ]] || kill -0 $$ 2>/dev/null && ps -o tty= -p $$ 2>/dev/null | grep -q '^?'; then
    echo "Background mode: child processes will survive after script exits"
    disown -a 2>/dev/null || true
    trap - INT TERM
    exit 0
fi

echo "Press Ctrl+C to stop the stack"

# Exit when any managed process stops; the cleanup trap will kill the rest
wait -n "${CHILD_PIDS[@]}"
