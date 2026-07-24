#!/usr/bin/env python3
"""Live dashboard + runtime settings for carriertech_agent.

Served by the agent's own HTTP server:
  GET  /dashboard           -> single-page HTML UI (no dependencies, polls)
  GET  /dashboard/data      -> JSON snapshot (settings, active requests, events, stats)
  POST /dashboard/settings  -> update runtime settings (validated, persisted)

State kept here: a ring buffer of compact events (fed by log_transcript and a
logging handler), the set of in-flight requests with context gauges, aggregate
counters, and the mutable RUNTIME settings that carriertech_agent and
task_orchestrator read instead of their env constants.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import Counter, deque
from typing import Any

log = logging.getLogger("agent_dashboard")

_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_PATH = os.environ.get(
    "CARRIERTECH_DASHBOARD_SETTINGS", os.path.join(_DIR, ".agent-dashboard-settings.json")
)

STARTED_AT = time.time()
_lock = threading.Lock()


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


# ---- runtime settings ------------------------------------------------------
# (name, default, type, min, max) — None min/max means unbounded / free choice.
_SETTING_SPECS: dict[str, dict[str, Any]] = {
    "orchestrator_enabled": {
        "default": os.environ.get("CARRIERTECH_ORCHESTRATOR", "on").strip().lower()
        not in {"0", "off", "false", "no"},
        "type": bool,
        "label": "Orchestrator (plan/execute/verify) enabled",
    },
    "framing_enabled": {
        "default": os.environ.get("CARRIERTECH_FRAMING_ENABLED", "on").strip().lower()
        not in {"0", "off", "false", "no"},
        "type": bool,
        "label": "Pre-task research + clarify (framing) phase",
    },
    "task_ledger_enabled": {
        "default": os.environ.get("CARRIERTECH_TASK_LEDGER", "on").strip().lower()
        not in {"0", "off", "false", "no"},
        "type": bool,
        "label": "Record task summaries to the ledger (for future context)",
    },
    "max_plan_steps": {
        "default": _env_int("CARRIERTECH_MAX_PLAN_STEPS", 6),
        "type": int, "min": 2, "max": 10,
        "label": "Max plan steps",
    },
    "step_max_iterations": {
        "default": _env_int("CARRIERTECH_STEP_MAX_ITERATIONS", 30),
        "type": int, "min": 2, "max": 80,
        "label": "Tool-call budget per subagent step",
    },
    "step_retries": {
        "default": _env_int("CARRIERTECH_STEP_RETRIES", 1),
        "type": int, "min": 0, "max": 3,
        "label": "Verification retries per step",
    },
    "max_tool_iterations": {
        "default": _env_int("CARRIERTECH_MAX_TOOL_ITERATIONS", 100),
        "type": int, "min": 4, "max": 250,
        "label": "Tool-call budget for direct (non-plan) requests",
    },
    "thinking": {
        "default": "auto",
        "type": str, "choices": ["auto", "on", "off"],
        "label": "Model reasoning (thinking) — off = fastest, on = most careful",
    },
    "overthinking_chars": {
        "default": 2000,
        "type": int, "min": 500, "max": 20000,
        "label": "Reasoning chars before the overthinking guard fires",
    },
    "temperature": {
        "default": 0.6,
        "type": float, "min": 0.0, "max": 2.0,
        "label": "Sampling temperature (lower = less fabrication; 0.6 = Qwen thinking-mode rec)",
    },
    "dry_multiplier": {
        "default": 0.0,
        "type": float, "min": 0.0, "max": 2.0,
        "label": "DRY sampler multiplier (keep 0 — nonzero mangles repeated exact strings)",
    },
    "repeat_penalty": {
        "default": 1.05,
        "type": float, "min": 1.0, "max": 1.5,
        "label": "Repeat penalty",
    },
    "default_max_tokens": {
        "default": _env_int("CARRIERTECH_DEFAULT_MAX_TOKENS", 16384),
        "type": int, "min": 256, "max": 65536,
        "label": "Default max output tokens",
    },
    "dynamic_tool_selection": {
        "default": os.environ.get("CARRIERTECH_DYNAMIC_TOOL_SELECTION", "on").strip().lower()
        not in {"0", "off", "false", "no"},
        "type": bool,
        "label": "Dynamic tool selection — only send tools relevant to the request (not all 136)",
    },
}

RUNTIME: dict[str, Any] = {k: spec["default"] for k, spec in _SETTING_SPECS.items()}


def _load_settings() -> None:
    if not os.path.exists(SETTINGS_PATH):
        return
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
        if isinstance(saved, dict):
            valid, _rejected = _validate(saved)
            RUNTIME.update(valid)
            log.info("Loaded %d dashboard setting(s) from %s", len(valid), SETTINGS_PATH)
    except Exception as exc:
        log.warning("Could not load dashboard settings: %s", exc)


def _save_settings() -> None:
    try:
        tmp = SETTINGS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(RUNTIME, fh, indent=2)
        os.replace(tmp, SETTINGS_PATH)
    except Exception as exc:
        log.warning("Could not save dashboard settings: %s", exc)


def _validate(incoming: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    valid: dict[str, Any] = {}
    rejected: dict[str, str] = {}
    for key, value in incoming.items():
        spec = _SETTING_SPECS.get(key)
        if spec is None:
            rejected[key] = "unknown setting"
            continue
        t = spec["type"]
        try:
            if t is bool:
                value = value if isinstance(value, bool) else str(value).lower() in {"1", "true", "on", "yes"}
            elif t is int:
                value = int(value)
            elif t is float:
                value = float(value)
            else:
                value = str(value)
        except (TypeError, ValueError):
            rejected[key] = "wrong type"
            continue
        if "choices" in spec and value not in spec["choices"]:
            rejected[key] = f"must be one of {spec['choices']}"
            continue
        if spec.get("min") is not None and not isinstance(value, bool) and value < spec["min"]:
            value = spec["min"]
        if spec.get("max") is not None and not isinstance(value, bool) and value > spec["max"]:
            value = spec["max"]
        valid[key] = value
    return valid, rejected


def get(key: str) -> Any:
    return RUNTIME.get(key, _SETTING_SPECS[key]["default"])


def update_settings(incoming: dict[str, Any]) -> dict[str, Any]:
    valid, rejected = _validate(incoming)
    with _lock:
        RUNTIME.update(valid)
        _save_settings()
    if valid:
        record("settings", summary="settings changed: " + ", ".join(f"{k}={v}" for k, v in valid.items()))
    return {"applied": valid, "rejected": rejected, "settings": dict(RUNTIME)}


# ---- events + state --------------------------------------------------------

EVENTS: deque[dict[str, Any]] = deque(maxlen=400)
ACTIVE: dict[str, dict[str, Any]] = {}
RECENT: deque[dict[str, Any]] = deque(maxlen=25)
TOOL_COUNTS: Counter[str] = Counter()
STATS = {
    "requests": 0,
    "subagent_steps": 0,
    "llm_turns": 0,
    "tool_calls": 0,
    "tool_errors": 0,
    "guard_events": 0,
    "prompt_tokens": 0,
    "completion_tokens": 0,
}


def record(kind: str, **fields: Any) -> None:
    EVENTS.appendleft({"ts": time.time(), "kind": kind, **fields})


def record_transcript(entry: dict[str, Any]) -> None:
    """Compact summary of a transcript entry into the event feed + counters."""
    try:
        event = entry.get("event", "")
        rid = entry.get("request_id", "")
        if event == "request":
            msgs = entry.get("messages") or []
            last = ""
            for m in reversed(msgs):
                if isinstance(m, dict) and m.get("role") == "user":
                    c = m.get("content")
                    last = c if isinstance(c, str) else "[multimodal]"
                    break
            record("request", rid=rid, summary=last[:160])
        elif event == "plan":
            steps = (entry.get("plan") or {}).get("steps") or []
            record("plan", rid=rid, summary=f"{len(steps)} steps: " + " | ".join(s.get("goal", "")[:50] for s in steps))
        elif event == "llm_response":
            with _lock:
                STATS["llm_turns"] += 1
                usage = entry.get("usage") or {}
                STATS["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
                STATS["completion_tokens"] += int(usage.get("completion_tokens") or 0)
            tc = entry.get("tool_calls") or []
            if not tc:
                content = (entry.get("content") or "")[:140]
                record("llm", rid=rid, summary=f"text turn ({entry.get('finish_reason')}): {content}")
        elif event == "tool_call":
            tool = entry.get("tool", "?")
            err = entry.get("error")
            args = entry.get("arguments")
            try:
                args_str = json.dumps(args, ensure_ascii=False)
            except Exception:
                args_str = str(args)
            result = str(entry.get("result") or "")[:120]
            with _lock:
                STATS["tool_calls"] += 1
                TOOL_COUNTS[tool] += 1
                if err:
                    STATS["tool_errors"] += 1
            record(
                "tool", rid=rid, tool=tool, error=bool(err),
                elapsed=entry.get("elapsed_s"),
                summary=f"{tool}({args_str[:110]}) -> {('ERROR: ' + str(err)) if err else result}",
            )
        elif event == "final_response":
            record("final", rid=rid, summary=f"[{entry.get('phase')}] " + (entry.get("content") or "")[:160])
    except Exception:
        log.exception("record_transcript failed")


class DashboardLogHandler(logging.Handler):
    """Feeds agent/orchestrator log lines into the event feed.

    WARNING+ from anywhere (guard triggers, failures); INFO only from the agent
    loggers for decision lines like 'Factual query detected; forcing tool call'.
    """

    _INFO_LOGGERS = {"carriertech_agent", "task_orchestrator"}

    def emit(self, record_: logging.LogRecord) -> None:
        try:
            if record_.name == "agent_dashboard":
                return
            if record_.levelno < logging.WARNING and record_.name not in self._INFO_LOGGERS:
                return
            msg = record_.getMessage()
            if record_.levelno >= logging.WARNING:
                with _lock:
                    STATS["guard_events"] += 1
                kind = "guard"
            else:
                if "Context check" in msg or "llama turn completed" in msg:
                    return  # tracked via gauges/usage already
                kind = "info"
            record(kind, level=record_.levelname, logger=record_.name, summary=msg[:220])
        except Exception:
            pass


def install_log_handler() -> None:
    handler = DashboardLogHandler()
    handler.setLevel(logging.INFO)
    logging.getLogger().addHandler(handler)


def request_started(rid: str, *, is_step: bool, nmsgs: int, preview: str) -> None:
    with _lock:
        STATS["requests"] += 1
        if is_step:
            STATS["subagent_steps"] += 1
        ACTIVE[rid] = {
            "rid": rid,
            "is_step": is_step,
            "nmsgs": nmsgs,
            "preview": preview[:140],
            "started": time.time(),
            "phase": 0,
            "tool_calls": 0,
            "ctx_estimate": 0,
            "n_ctx": 0,
            "step": "",
            "step_goal": "",
        }


def request_update(rid: str, **fields: Any) -> None:
    with _lock:
        entry = ACTIVE.get(rid)
        if entry is not None:
            entry.update(fields)


def request_finished(rid: str, status: str = "ok") -> None:
    with _lock:
        entry = ACTIVE.pop(rid, None)
        if entry is not None:
            entry["status"] = status
            entry["duration"] = round(time.time() - entry["started"], 1)
            RECENT.appendleft(entry)


def snapshot(health: dict[str, Any] | None = None) -> dict[str, Any]:
    with _lock:
        return {
            "now": time.time(),
            "started_at": STARTED_AT,
            "uptime_s": round(time.time() - STARTED_AT, 0),
            "settings": dict(RUNTIME),
            "setting_specs": {
                k: {kk: vv for kk, vv in spec.items() if kk != "type"} | {"type": spec["type"].__name__}
                for k, spec in _SETTING_SPECS.items()
            },
            "active": sorted(ACTIVE.values(), key=lambda e: e["started"]),
            "recent": list(RECENT),
            "events": list(EVENTS)[:250],
            "stats": dict(STATS),
            "tool_counts": TOOL_COUNTS.most_common(15),
            "health": health or {},
        }


_load_settings()


# ---- UI ---------------------------------------------------------------------

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>CarrierTech Agent Dashboard</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root { --bg:#0d1117; --panel:#161b22; --border:#30363d; --text:#e6edf3; --dim:#8b949e;
        --accent:#58a6ff; --ok:#3fb950; --warn:#d29922; --err:#f85149; --step:#bc8cff; }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--text);
       font:14px/1.45 -apple-system,'Segoe UI',Roboto,sans-serif; }
header { display:flex; flex-wrap:wrap; gap:18px; align-items:baseline;
         padding:12px 18px; border-bottom:1px solid var(--border); background:var(--panel); }
header h1 { font-size:17px; margin:0; }
header .pill { color:var(--dim); font-size:12.5px; }
header .pill b { color:var(--text); }
.grid { display:grid; grid-template-columns: 340px 1fr 1fr; gap:14px; padding:14px 18px; }
@media (max-width:1100px){ .grid { grid-template-columns:1fr; } }
.panel { background:var(--panel); border:1px solid var(--border); border-radius:8px; padding:12px 14px; }
.panel h2 { font-size:13px; margin:0 0 10px; color:var(--dim); text-transform:uppercase; letter-spacing:.06em; }
.col { display:flex; flex-direction:column; gap:14px; min-width:0; }
/* settings */
.set { display:flex; align-items:center; justify-content:space-between; gap:8px; margin:7px 0; }
.set label { color:var(--text); font-size:13px; flex:1; }
.set input, .set select { background:var(--bg); color:var(--text); border:1px solid var(--border);
     border-radius:5px; padding:4px 7px; width:90px; font-size:13px; }
.set input[type=checkbox]{ width:auto; }
button { background:#1f6feb; color:#fff; border:0; border-radius:6px; padding:7px 14px;
         font-size:13px; cursor:pointer; margin-top:8px; }
button:hover { background:#388bfd; }
#saveMsg { font-size:12.5px; color:var(--ok); margin-left:10px; }
/* stats */
.stats { display:grid; grid-template-columns:repeat(2,1fr); gap:8px; }
.stat { background:var(--bg); border:1px solid var(--border); border-radius:6px; padding:8px 10px; }
.stat .v { font-size:19px; font-weight:600; }
.stat .k { font-size:11.5px; color:var(--dim); }
/* active requests */
.req { border:1px solid var(--border); border-radius:6px; padding:8px 10px; margin-bottom:8px; background:var(--bg); }
.req .top { display:flex; justify-content:space-between; gap:8px; font-size:12.5px; color:var(--dim); }
.req .prev { margin:4px 0 6px; font-size:13px; word-break:break-word; }
.badge { font-size:10.5px; padding:1px 7px; border-radius:10px; border:1px solid var(--border); }
.badge.step { color:var(--step); border-color:var(--step); }
.badge.main { color:var(--accent); border-color:var(--accent); }
.bar { height:7px; background:#21262d; border-radius:4px; overflow:hidden; }
.bar i { display:block; height:100%; background:var(--ok); border-radius:4px; transition:width .5s; }
.bar i.hot { background:var(--warn); } .bar i.crit { background:var(--err); }
.ctxlabel { font-size:11.5px; color:var(--dim); margin-top:3px; }
/* feeds */
.feed { max-height:460px; overflow-y:auto; font-size:12.5px; }
.ev { padding:4px 6px; border-bottom:1px solid #21262d; word-break:break-word; }
.ev time { color:var(--dim); margin-right:7px; font-size:11px; }
.ev.tool  { color:#a5d6ff; } .ev.tool.err { color:var(--err); }
.ev.guard { color:var(--warn); } .ev.final { color:var(--ok); }
.ev.plan  { color:var(--step); } .ev.request { color:var(--text); font-weight:600; }
.ev.info, .ev.llm { color:var(--dim); }
table { width:100%; border-collapse:collapse; font-size:12.5px; }
td, th { padding:3px 6px; text-align:left; border-bottom:1px solid #21262d; }
th { color:var(--dim); font-weight:500; }
td.num { text-align:right; }
#filter { width:100%; background:var(--bg); color:var(--text); border:1px solid var(--border);
          border-radius:5px; padding:5px 8px; margin-bottom:8px; font-size:13px; }
.empty { color:var(--dim); font-size:12.5px; padding:6px 2px; }
</style>
</head>
<body>
<header>
  <h1>CarrierTech Agent</h1>
  <span class="pill">model <b id="hModel">–</b></span>
  <span class="pill">tools <b id="hTools">–</b></span>
  <span class="pill">uptime <b id="hUptime">–</b></span>
  <span class="pill">active <b id="hActive">–</b></span>
  <span class="pill" id="hErr" style="color:var(--err)"></span>
</header>

<div class="grid">
  <div class="col">
    <div class="panel">
      <h2>Runtime settings</h2>
      <div id="settings"></div>
      <button onclick="saveSettings()">Apply</button><span id="saveMsg"></span>
      <div class="ctxlabel" style="margin-top:8px">Saved to disk; survives agent restarts. Applies to the next request.</div>
    </div>
    <div class="panel">
      <h2>Totals (since agent start)</h2>
      <div class="stats" id="stats"></div>
    </div>
    <div class="panel">
      <h2>Tool usage</h2>
      <table id="toolCounts"></table>
    </div>
  </div>

  <div class="col">
    <div class="panel">
      <h2>Active requests &amp; subagents</h2>
      <div id="active"><div class="empty">idle</div></div>
    </div>
    <div class="panel">
      <h2>Recent requests</h2>
      <table id="recent"><tr><th>req</th><th>type</th><th>what</th><th class="num">tools</th><th class="num">secs</th><th>status</th></tr></table>
    </div>
  </div>

  <div class="col">
    <div class="panel">
      <h2>Live feed — tool calls, plans, guards</h2>
      <input id="filter" placeholder="filter (e.g. tool name, 'guard', request id)…" oninput="renderEvents()">
      <div class="feed" id="events"></div>
    </div>
  </div>
</div>

<script>
let DATA = null;
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmtDur = s => s >= 3600 ? (s/3600).toFixed(1)+'h' : s >= 60 ? Math.round(s/60)+'m' : Math.round(s)+'s';
const fmtTime = ts => new Date(ts*1000).toLocaleTimeString();

async function poll() {
  try {
    const r = await fetch('/dashboard/data');
    DATA = await r.json();
    $('hErr').textContent = '';
    render();
  } catch (e) { $('hErr').textContent = 'connection lost'; }
  setTimeout(poll, 2000);
}

let settingsBuilt = false;
function render() {
  const d = DATA;
  $('hModel').textContent = (d.health.llama_base_url||'') && (d.health.tool_names ? '' : '');
  $('hModel').textContent = d.health.model || d.health.llama_base_url || '–';
  $('hTools').textContent = d.health.tool_count ?? '–';
  $('hUptime').textContent = fmtDur(d.uptime_s);
  $('hActive').textContent = d.active.length;
  if (!settingsBuilt) { buildSettings(d); settingsBuilt = true; }
  renderStats(d); renderActive(d); renderRecent(d); renderToolCounts(d); renderEvents();
}

function buildSettings(d) {
  const c = $('settings'); c.innerHTML = '';
  for (const [k, spec] of Object.entries(d.setting_specs)) {
    const v = d.settings[k];
    const row = document.createElement('div'); row.className = 'set';
    const lab = document.createElement('label'); lab.textContent = spec.label || k; lab.title = k;
    row.appendChild(lab);
    let inp;
    if (spec.type === 'bool') {
      inp = document.createElement('input'); inp.type = 'checkbox'; inp.checked = !!v;
    } else if (spec.choices) {
      inp = document.createElement('select');
      for (const ch of spec.choices) {
        const o = document.createElement('option'); o.value = o.textContent = ch;
        if (ch === v) o.selected = true; inp.appendChild(o);
      }
    } else {
      inp = document.createElement('input'); inp.type = 'number'; inp.value = v;
      if (spec.min != null) inp.min = spec.min; if (spec.max != null) inp.max = spec.max;
      if (spec.type === 'float') inp.step = '0.05';
    }
    inp.dataset.key = k; inp.dataset.type = spec.type;
    row.appendChild(inp); c.appendChild(row);
  }
}

async function saveSettings() {
  const body = {};
  for (const inp of $('settings').querySelectorAll('[data-key]')) {
    const k = inp.dataset.key, t = inp.dataset.type;
    body[k] = t === 'bool' ? inp.checked : t === 'int' ? parseInt(inp.value) : t === 'float' ? parseFloat(inp.value) : inp.value;
  }
  const r = await fetch('/dashboard/settings', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
  const res = await r.json();
  $('saveMsg').textContent = Object.keys(res.rejected||{}).length ? 'some rejected: '+JSON.stringify(res.rejected) : 'applied ✓';
  setTimeout(()=> $('saveMsg').textContent='', 4000);
}

function renderStats(d) {
  const s = d.stats;
  const items = [
    ['requests', s.requests], ['subagent steps', s.subagent_steps],
    ['LLM turns', s.llm_turns], ['tool calls', s.tool_calls],
    ['tool errors', s.tool_errors], ['guard events', s.guard_events],
    ['prompt tok', s.prompt_tokens.toLocaleString()], ['output tok', s.completion_tokens.toLocaleString()],
  ];
  $('stats').innerHTML = items.map(([k,v]) => `<div class="stat"><div class="v">${v}</div><div class="k">${k}</div></div>`).join('');
}

function renderActive(d) {
  const c = $('active');
  if (!d.active.length) { c.innerHTML = '<div class="empty">idle — no requests in flight</div>'; return; }
  c.innerHTML = d.active.map(a => {
    const age = fmtDur(d.now - a.started);
    const pct = a.n_ctx ? Math.min(100, Math.round(100*a.ctx_estimate/a.n_ctx)) : 0;
    const cls = pct > 80 ? 'crit' : pct > 55 ? 'hot' : '';
    const badge = a.is_step ? '<span class="badge step">subagent</span>' : '<span class="badge main">main</span>';
    const step = a.step ? ` · step ${esc(a.step)} ${esc(a.step_goal)}` : '';
    return `<div class="req">
      <div class="top"><span>${badge} <b>${esc(a.rid)}</b>${step}</span><span>${age} · ${a.tool_calls} tool calls</span></div>
      <div class="prev">${esc(a.preview)}</div>
      <div class="bar"><i class="${cls}" style="width:${pct}%"></i></div>
      <div class="ctxlabel">context ~${(a.ctx_estimate||0).toLocaleString()} / ${(a.n_ctx||0).toLocaleString()} tokens (${pct}%)</div>
    </div>`;
  }).join('');
}

function renderRecent(d) {
  const rows = d.recent.map(r => `<tr>
    <td>${esc(r.rid)}</td>
    <td>${r.is_step ? '<span class="badge step">step</span>' : '<span class="badge main">main</span>'}</td>
    <td>${esc((r.step_goal || r.preview).slice(0,60))}</td>
    <td class="num">${r.tool_calls}</td><td class="num">${r.duration}</td>
    <td style="color:${String(r.status).startsWith('ok') ? 'var(--ok)' : 'var(--err)'}">${esc(r.status)}</td>
  </tr>`).join('');
  $('recent').innerHTML = '<tr><th>req</th><th>type</th><th>what</th><th class="num">tools</th><th class="num">secs</th><th>status</th></tr>' + (rows || '');
}

function renderToolCounts(d) {
  $('toolCounts').innerHTML = '<tr><th>tool</th><th class="num">calls</th></tr>' +
    d.tool_counts.map(([t,n]) => `<tr><td>${esc(t)}</td><td class="num">${n}</td></tr>`).join('');
}

function renderEvents() {
  if (!DATA) return;
  const q = $('filter').value.toLowerCase();
  const evs = DATA.events.filter(e => !q || JSON.stringify(e).toLowerCase().includes(q));
  $('events').innerHTML = evs.map(e => {
    const cls = e.kind + (e.error ? ' err' : '');
    const rid = e.rid ? `<b>${esc(e.rid)}</b> ` : '';
    return `<div class="ev ${cls}"><time>${fmtTime(e.ts)}</time>${rid}${esc(e.summary)}</div>`;
  }).join('') || '<div class="empty">no events</div>';
}

poll();
</script>
</body>
</html>
"""
