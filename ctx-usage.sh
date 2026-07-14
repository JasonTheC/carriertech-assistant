#!/usr/bin/env bash
# Show llama-server context usage + estimate next-request prompt size from saved
# Discord history.
# Usage: ./ctx-usage.sh [base-url]   (default http://127.0.0.1:8080)
set -e
BASE="${1:-http://127.0.0.1:8080}"
HIST="${DISCORD_HISTORY_STORE_PATH:-/home/server/Desktop/Agent/.discord-agent-history.json}"

python3 - "$BASE" "$HIST" <<'PY'
import json, sys, os, urllib.request

base, hist_path = sys.argv[1], sys.argv[2]

def fetch(path, payload=None):
    url = base.rstrip('/') + path
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method='POST' if data else 'GET',
                                 headers={'Content-Type':'application/json'} if data else {})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())

def bar(pct, w=40):
    fill = max(0, min(w, int(w * pct / 100)))
    return '#' * fill + '-' * (w - fill)

try:
    slots = fetch('/slots')
except Exception as e:
    print(f'failed to read /slots: {e}', file=sys.stderr); sys.exit(1)

print('=== llama-server slots ===')
for s in slots:
    sid = s.get('id', '?')
    n_ctx = s.get('n_ctx', 0)
    proc = s.get('is_processing', False)
    nt = (s.get('next_token') or [{}])[0]
    n_decoded = nt.get('n_decoded', 0)
    n_remain  = nt.get('n_remain', 0)
    state = 'PROCESSING' if proc else 'idle'
    if proc:
        max_tok = s.get('params', {}).get('max_tokens', 0) or (n_decoded + n_remain)
        pct = 100.0 * n_decoded / max_tok if max_tok else 0
        print(f'slot {sid} [{state:>10}] gen [{bar(pct)}] {n_decoded:>5}/{max_tok} tokens decoded, {n_remain} remaining')
    else:
        print(f'slot {sid} [{state:>10}] n_ctx={n_ctx}  (last gen: {n_decoded} tokens)')

if not hist_path or not os.path.exists(hist_path):
    print(f'\n(no history file at {hist_path} -- skipping prompt-size estimate)')
    sys.exit(0)

try:
    with open(hist_path) as fh:
        hist = json.load(fh)
except Exception as e:
    print(f'\nfailed to read {hist_path}: {e}', file=sys.stderr); sys.exit(0)

n_ctx = slots[0].get('n_ctx', 262144) if slots else 262144
print(f'\n=== saved Discord conversations ({hist_path}) ===')
for key, msgs in hist.items():
    if not isinstance(msgs, list): continue
    text = '\n'.join(str(m.get('content','')) for m in msgs if isinstance(m, dict))
    try:
        tok = fetch('/tokenize', {'content': text})
        n = len(tok.get('tokens', []))
    except Exception:
        n = -1
    pct = 100.0 * n / n_ctx if n_ctx and n >= 0 else 0
    label = key if len(key) <= 40 else key[:37] + '...'
    if n < 0:
        print(f'{label:<42} {len(msgs):>4} msgs  tokenize failed')
    else:
        print(f'{label:<42} {len(msgs):>4} msgs  [{bar(pct,30)}] {n:>6}/{n_ctx} ({pct:5.2f}%)')
PY
