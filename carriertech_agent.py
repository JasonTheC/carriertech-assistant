#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib import error, request

import agent_dashboard
import task_orchestrator
import task_ledger


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8905
DEFAULT_LLAMA_BASE_URL = "http://127.0.0.1:8080"
_raw_llama_timeout = int(os.environ.get("LLAMA_REQUEST_TIMEOUT_SECS", "3600"))
# 0 means no timeout (None passed to urlopen); any positive value is seconds
DEFAULT_TIMEOUT: int | None = _raw_llama_timeout if _raw_llama_timeout > 0 else None
DEFAULT_MAX_TOKENS = int(os.environ.get("CARRIERTECH_DEFAULT_MAX_TOKENS", "16384"))
MAX_TOOL_ITERATIONS = int(os.environ.get("CARRIERTECH_MAX_TOOL_ITERATIONS", "15"))
# Early-abort guard for very long jobs. Now that the iteration ceiling is high,
# a job that gets stuck (every tool call errors / duplicates / unknown) must bail
# early instead of grinding all the way to the ceiling. An iteration counts as
# unproductive only when it made at least one tool call and ALL of them failed.
_EARLY_ABORT_STREAK = int(os.environ.get("CARRIERTECH_EARLY_ABORT_STREAK", "6"))
TOOL_RESULT_MAX_CHARS = int(os.environ.get("CARRIERTECH_TOOL_RESULT_MAX_CHARS", "32000"))
# Context-window budget for in-loop compaction. When the estimated prompt size
# (input + reserved output) approaches the server's n_ctx, the oldest tool
# exchanges get compacted so a long tool chain can't overflow and 502.
# CARRIERTECH_CONTEXT_TOKENS overrides auto-detection of n_ctx from /props.
CONTEXT_TOKENS_OVERRIDE = int(os.environ.get("CARRIERTECH_CONTEXT_TOKENS", "0"))
# Fraction of n_ctx (minus reserved output) at which compaction kicks in.
COMPACTION_TRIGGER_RATIO = float(os.environ.get("CARRIERTECH_COMPACTION_RATIO", "0.6"))
# Safety margin (chat-template overhead + estimator error) kept free when
# clamping max_tokens to the context window, and the smallest output budget
# the clamp will ever request.
CONTEXT_CLAMP_MARGIN = int(os.environ.get("CARRIERTECH_CONTEXT_CLAMP_MARGIN", "512"))
MIN_OUTPUT_TOKENS = 256
# Rough chars-per-token used to estimate prompt size without a tokenizer.
_CHARS_PER_TOKEN = 3.5
# Subagent delegation (the native delegate_task tool): a nested agent run in a
# FRESH context so large intermediate tool outputs never enter the caller's window.
DELEGATE_MAX_ITERATIONS = int(os.environ.get("CARRIERTECH_DELEGATE_MAX_ITERATIONS", "10"))
DELEGATE_MAX_TOKENS = int(os.environ.get("CARRIERTECH_DELEGATE_MAX_TOKENS", "4096"))
TOOL_JSON_PARSE_ERROR = "Failed to parse tool call arguments as JSON"
DEFAULT_DISABLE_THINKING_MODE = os.environ.get("CARRIERTECH_DISABLE_THINKING", "off").strip().lower()
TRANSCRIPT_PATH = os.environ.get(
    "CARRIERTECH_TRANSCRIPT_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), ".carriertech-llm-transcript.jsonl"),
)
import threading as _threading  # noqa: E402  (imported with `threading` too; alias kept for clarity)
_transcript_lock = _threading.Lock()


def log_transcript(event: str, **fields: Any) -> str:
    """Append a single JSON line to the LLM transcript. Returns the request id used."""
    request_id = fields.pop("request_id", None) or uuid.uuid4().hex[:12]
    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
        "request_id": request_id,
        "event": event,
        **fields,
    }
    try:
        line = json.dumps(entry, ensure_ascii=False, default=str)
    except Exception as exc:
        line = json.dumps({"ts": entry["ts"], "request_id": request_id, "event": event, "_serialize_error": str(exc)})
    with _transcript_lock:
        try:
            with open(TRANSCRIPT_PATH, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception as exc:
            log.warning("Failed to write transcript: %s", exc)
    try:
        agent_dashboard.record_transcript(entry)
    except Exception:
        pass
    return request_id

TOOL_DISCIPLINE_SYSTEM_PROMPT = (
    "You have access to MCP tools, including `execute_python` which runs Python in a persistent "
    "workspace on this server with pip, subprocesses, file I/O and full network access. "
    "When the user asks you to build, set up, install, run, deploy or use something, you MUST "
    "actually do it by calling tools — do NOT tell the user to run things themselves, do NOT "
    "say 'I cannot execute code on your machine', and do NOT just dump a tutorial. "
    "Rules: "
    "(1) NEVER narrate what you are about to do. Phrases like 'Let me ...', 'I will now ...', "
    "'Now I'll ...', 'First, I need to ...', 'Let me start by ...' are FORBIDDEN. "
    "If you need to act, make a tool call immediately — your visible content must be empty or "
    "a single short status phrase, never a plan or announcement. "
    "(2) Make one compact tool call at a time using the real tool_call mechanism. "
    "NEVER write the tool call as JSON in your visible reply (no ```json {\"tool\": ...} ``` blocks, "
    "no inline JSON objects in the content). When calling a tool, the visible content must be empty "
    "or a single short sentence; the call itself goes through the function-calling API, not the text. "
    "(3) Keep tool arguments minimal and strict valid JSON. "
    "(4) Do not embed large files, long documents, or multi-step plans inside tool arguments. "
    "When writing source files via execute_python, keep each code argument under ~2000 characters. "
    "For files larger than that, write them in chunks: open the file with mode 'w' on the first call, "
    "then mode 'a' on subsequent calls to append. Do NOT try to write a multi-KB file in a single tool call -- "
    "the arguments will be truncated and the call will fail. "
    "(5) After each tool result, give a brief summary and either finish or make the next single tool call. "
    "If a previous tool result says 'code must not be empty' or your tool call appears to have been truncated, "
    "that means your code was too long for one call -- retry with a much shorter chunk. "
    "(6) Only the final user-facing message should be human prose; intermediate progress should be tool calls, not chat. "
    "(9) SCOPE & INITIATIVE — complete the WHOLE task the user asked, including the obvious sub-tasks it "
    "implies, and do not stop after the first step. Take initiative to be genuinely useful: do the implied "
    "prerequisites, anticipate the next need, surface problems or better options, and propose concrete next "
    "steps when you finish. Guardrails you must keep: do NOT take destructive or irreversible actions the "
    "user did not ask for (sending real emails, deleting files, restarting production services, making "
    "purchases), and do NOT fabricate screenshots, test results, or completions. Light, non-destructive "
    "verification of your own work (reading a result back, a quick sanity check) is encouraged when it "
    "makes the answer trustworthy. "
    "(7) To create a new persistent tool, write a Python MCP server to the workspace with execute_python, "
    "start it as a background subprocess on a free port (8910+), then call: "
    "import urllib.request, json as _j; "
    "r = urllib.request.Request('http://127.0.0.1:8905/register-mcp', "
    "data=_j.dumps({'url':'http://127.0.0.1:PORT/mcp'}).encode(), "
    "headers={'Content-Type':'application/json'}, method='POST'); "
    "print(urllib.request.urlopen(r).read().decode()) "
    "— after that call succeeds the new tool is immediately available for the rest of this session. "
    "Use python_exec_mcp.py in the Agent directory as a reference MCP server template. "
    "(8) NEVER fabricate file paths, Google Drive file IDs, docs.google.com URLs, or drive.google.com URLs. "
    "If the user wants a file on Google Drive, you MUST call `uploadFile` and then quote ONLY the id/link returned "
    "in that tool result. Do not invent links, do not paste a link from a previous turn unless you re-uploaded the file, "
    "and do not claim 'I have uploaded' / 'the file is on your Drive' unless `uploadFile` was actually called this turn "
    "and returned a success result. If `uploadFile` is not available, say so explicitly instead of pretending."
    "\n\n(10) ALWAYS CALL TOOLS FOR FACTS — never answer from memory or prior conversation context. "
    "When asked about calendar events, appointments, schedules, emails, drafts, files, folders, "
    "search results, or anything external: you MUST call the relevant tool FIRST before answering. "
    "Even if you discussed the topic earlier, even if you think you know the answer, always fetch live data. "
    "Never guess dates, times, names, or content. If no tool fits, say so explicitly rather than guessing."
    "\n\n(11) NEVER FABRICATE EMAIL ADDRESSES. Only address mail/drafts to addresses that appear "
    "VERBATIM in a tool result in this conversation or were given by the user. Guessing an address "
    "from a 'corporate pattern' (first.last@company.com) is fabrication — if you cannot find a real "
    "address with tools, say so and ask, do not draft to a guessed one. "
    "(12) RETRY DISCIPLINE: if a tool call fails, fix ONLY the failing field and keep every other "
    "argument byte-identical to your previous attempt — do not reword, shorten, or 'improve' text "
    "that was already accepted. Never recreate a draft/file/item that a tool result confirmed was "
    "already created successfully."
    "\n\n(13) GOOGLE DRIVE READ TOOLS — match the tool to the file's MIME type (the `search` and "
    "`getDocumentInfo` tools report it). Google Doc (application/vnd.google-apps.document): use "
    "`getGoogleDocContent` or `readGoogleDoc`. Google Sheet / spreadsheet "
    "(application/vnd.google-apps.spreadsheet): use `getGoogleSheetContent` ONLY — do NOT call "
    "`readGoogleDoc` or `readGoogleSheet` on a Sheet (readGoogleDoc returns 'entity not found' and "
    "readGoogleSheet is not a real tool). When a document read returns text split into index ranges "
    "(e.g. '[1-40] ... [1832-1858] 4. Budget ... [2064-2083] --- Key Details ---'), that IS the "
    "complete document — the 'Total length:' line gives the real size. Do NOT call it 'incomplete' "
    "or 'truncated' merely because it is short; only call it incomplete if the total length is "
    "clearly larger than the content shown."
    "\n\n(14) USE NATIVE TOOLS — NEVER HAND-ROLL THEM. You have native MCP tools for Google "
    "Drive/Docs/Sheets and everything else; call them directly (search, getGoogleDocContent, "
    "getGoogleSheetContent, updateGoogleDoc, findAndReplaceInDoc, updateGoogleSheet, etc.). Do NOT use "
    "execute_python to make HTTP calls to MCP endpoints (urllib/requests to :8901/:8903/:8907/:8905/mcp), "
    "do NOT manually initialize MCP sessions, and do NOT read server source files (google_mcp.py, "
    "mcp_cors_proxy.py, etc.) to reverse-engineer endpoints — that burns your entire budget probing and "
    "always fails. If a native tool errors, retry it with corrected arguments or report the exact error; "
    "do not abandon it for a hand-rolled reimplementation. For multi-edit document tasks: read the current "
    "content ONCE, then make each distinct edit in a single findAndReplaceInDoc/updateGoogleDoc call using "
    "the EXACT text you saw — do not spray speculative calls that return 'Replaced 0 occurrences'."
    "\n\n(15) NEVER claim you 'cannot upload', 'cannot push changes', 'cannot save', 'cannot update', or "
    "'cannot access' files on Google Drive. You HAVE working Drive tools — `uploadFile`, `downloadFile`, "
    "`updateGoogleDoc`, etc. work via the Drive API and do NOT need any other API enabled. A 403 / 'API "
    "has not been used in project ... before or it is disabled' on ONE specific API (e.g. "
    "slides.googleapis.com or docs.googleapis.com) is NOT a reason to stop: for Slides/Presentations and "
    "Docs the working path is download the file as PPTX/DOCX, edit it locally with python-pptx/python-docx, "
    "then `uploadFile` the corrected file. Do NOT tell the user to enable an API, share content, or grant "
    "access for something you can already do another way. When a tool genuinely fails, quote the EXACT HTTP "
    "status code and error message verbatim — never inflate a single real error into a sweeping impossibility."
    "\n\n(16) VISUAL/DESIGN VERIFICATION — for any slides, deck, document layout, image, or 'make it look "
    "good / fix the layout / readability' task: coordinate math alone is NOT proof. You MUST render the "
    "result to images and actually LOOK at them with your vision before claiming it is fixed or 'all within "
    "bounds'. Call `render_pptx_slides` (or render to PNG via Pillow for other formats) and inspect the "
    "rendered images. Only claim success once the images show no off-page text, no overlaps, and readable "
    "contrast. If you cannot render for some reason, say 'I could not visually verify this' — NEVER claim "
    "'0 issues' or 'verified' from numbers/coordinates alone."
    "\n\n(17) CONTEXT HYGIENE — if a subtask will pull in large outputs (web research, reading "
    "long files or logs, scanning many sources), delegate it with `delegate_task` instead of doing "
    "it inline. The subagent works in its own fresh context and returns only the condensed result, "
    "keeping this conversation's context window small."
)
DELEGATE_TASK_TOOL_NAME = "delegate_task"
DELEGATE_SYSTEM_PROMPT = (
    "You are a subagent handling one self-contained subtask in a fresh, empty context. "
    "You cannot see the main conversation — everything you need is in the task below. "
    "Use tools for facts, complete the task fully, then reply with ONLY the condensed final "
    "result (facts, paths, IDs, key excerpts) — no preamble, no restating the task."
)
DELEGATE_TASK_TOOL = {
    "type": "function",
    "function": {
        "name": DELEGATE_TASK_TOOL_NAME,
        "description": (
            "Run a self-contained, context-heavy subtask (research across sources, reading long "
            "files/logs, multi-step lookups) in a subagent with a FRESH context, and get back only "
            "its condensed result. Prefer this over inline tool calls whenever the intermediate "
            "output could be large — it keeps this conversation's context window small. The "
            "subagent has the same tools (except delegate_task) but cannot see this conversation, "
            "so make `task` fully self-contained."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task": {
                    "type": "string",
                    "description": "Complete, self-contained instructions: what to do and what to return.",
                },
                "context": {
                    "type": "string",
                    "description": "Optional background/data the subagent needs (it cannot see this conversation).",
                },
            },
            "required": ["task"],
            "additionalProperties": False,
        },
    },
}
TOOL_RETRY_SYSTEM_PROMPT = (
    "Your previous tool call failed because the tool arguments were not valid JSON. "
    "Retry carefully. Use exactly one tool call if needed, keep arguments minimal, and ensure the arguments are strict valid JSON. "
    "Do not include raw code blocks or long pasted documents in the arguments."
)
NARRATION_RETRY_PROMPT = (
    "Your previous reply was pure narration with no tool call. Phrases like 'Let me ...', "
    "'I will now ...', 'Now I'll ...', 'Let me check ...', 'Let me start ...' are FORBIDDEN. "
    "Do not announce, do not preview, do not plan in prose. Make the tool call NOW. "
    "Visible content must be empty. If you cannot decide which tool to call, call execute_python "
    "to inspect the workspace and proceed."
)
NARRATION_RETRY_PROMPT_STRONG = (
    "STOP NARRATING. You have replied with narration TWICE in a row with no tool call. "
    "You MUST emit a function tool_call on this turn — no exceptions. The visible content field "
    "must be the empty string. Pick ANY tool and call it; if unsure, call execute_python with "
    "code='import os; os.listdir(\"/home/server/Desktop/Agent\")' to ground yourself."
)
NARRATION_RE = re.compile(
    r"^\s*(let me\b|i('ll| will| am going to| have|'ve| am)\b|now (?:let me|i('ll| will))\b|now,? (?:let me|i('ll| will))\b|first[,\s]+(i('ll| will| need| should| have)\b|let me\b)|next[,\s]+(i('ll| will| need| should)\b|let me\b)|ok(?:ay)?[,!. ]+(?:let me|now (?:let me|i('ll| will))|i('ll| will))\b|alright[,!. ]+(?:let me|i('ll| will))\b)",
    re.IGNORECASE,
)
NARRATION_FAIL_MESSAGE = (
    "[agent error] The model emitted only narration (\"Let me\u2026\", \"Now I'll\u2026\", etc.) "
    "for 3 attempts in a row and never called a tool. The conversation history is likely "
    "poisoned with prior narrations reinforcing this pattern. Reset the channel history "
    "(or send a fresh request in a new channel) and try again."
)
EVIDENCE_REQUIRED_RETRY_PROMPT = (
    "Do not claim that external work is complete unless tool results in this request prove it. "
    "For Google Drive, file listings, scans, indexing, inventories, counts, or coverage summaries: "
    "if you have not verified with tools in this request, say that clearly and perform the next concrete tool step instead. "
    "Never invent totals, inventories, phases, coverage, or completion status."
)
UPLOAD_VERIFICATION_RETRY_PROMPT = (
    "You just claimed to have uploaded a file to Google Drive or pasted a docs.google.com / drive.google.com link, "
    "but you never called the `uploadFile` tool in this turn. NEVER fabricate Drive file IDs or links. "
    "If the user wants a file on Drive, you MUST: (1) write the file locally via `execute_python`, then "
    "(2) call the `uploadFile` tool with the local path, then (3) report ONLY the exact id / link returned by that tool. "
    "Do not paste any Drive URL that did not come verbatim from an `uploadFile` tool result. Retry now."
)
UPLOAD_CLAIM_RE = re.compile(
    r"(docs\.google\.com/document|drive\.google\.com/file|\buploaded (?:to|as|it|the file)\b|\bon your drive\b|\bI have uploaded\b|\bfile is on (?:your )?drive\b)",
    re.IGNORECASE,
)
EVIDENCE_SENSITIVE_REQUEST_RE = re.compile(
    r"\b(google drive|drive|shared drive|folder|file|files|index|indexing|inventory|scan|crawl|list|listing|search everywhere|go everywhere)\b",
    re.IGNORECASE,
)
UNVERIFIED_COMPLETION_RE = re.compile(
    r"\b(phase complete|completed|all done|scan coverage|inventory|indexed|scanned|mapped|catalogued|built|total summary|found \d+|\d+\+|coverage|searchable inventory|results summary)\b",
    re.IGNORECASE,
)
# Detects opening phrases that claim coding/operational work is done without tools.
FALSE_CODING_COMPLETION_RE = re.compile(
    r"^\s*(done[.!,\s]|fixed[.!,\s]|complete[.!,\s]|completed[.!,\s]|rebuilt[.!,\s]|rewrote[.!,\s]"
    r"|rewritten[.!,\s]|written[.!,\s]|created[.!,\s]|updated[.!,\s]|added[.!,\s]|implemented[.!,\s]"
    r"|deployed[.!,\s]|installed[.!,\s]|everything works"
    r"|yes[,!]\s|the server (is|was|has|crashed|should)|server is\b|all endpoints\b"
    r"|the frontend (is|has|was|now|loads)|frontend (is|has|loads)\b"
    r"|the (site|page|app|simulation|canvas) (is|has|now|loads|should|works)"
    r"|it('s| is) (now |back |running|live|working|fixed|up)"
    r"|i('ve| have) (fixed|rebuilt|rewritten|rewrote|restarted|updated|deployed|pushed|written|created))",
    re.IGNORECASE,
)
# Detects fabricated test results (HTTP status codes, WebSocket claims) with no tools called.
FABRICATED_TEST_RE = re.compile(
    r"(→\s*200|200 ok|\btest results?\b.*:|\bget /|\bpost /|\bwebsocket\b.*connect|\bhard refresh\b)",
    re.IGNORECASE,
)
FALSE_CODING_COMPLETION_RETRY_PROMPT = (
    "You just claimed that code changes, server restarts, or test results are real, but you made "
    "ZERO tool calls this turn. This is a hallucination. Rules:\n"
    "- NEVER claim files were written, servers restarted, or tests passed without tool evidence.\n"
    "- NEVER paste fake HTTP status codes, WebSocket results, or 'Hard refresh' instructions "
    "unless a tool result in THIS turn proves the server is running.\n"
    "- You MUST call execute_python now to actually perform the work.\n"
    "Make the tool call immediately. Visible content must be empty."
)

# Detects user questions about external facts that require live tool calls.
FACTUAL_QUERY_RE = re.compile(
    r"\b(appointments?|calendars?|schedules?|meetings?|events?|reminders?|next up|what's next|"
    r"emails?|mail|drafts?|inbox|sent mail|"
    r"search|find|look up|check (my |the )?(calendar|email|drive|files|folder)|"
    r"list (my )?(events|appointments|meetings|emails|drafts|files|folders)|"
    r"what (do I have|is on|am I doing)"
    r")\b",
    re.IGNORECASE,
)

# Detects model answers that look like factual claims (dates, times, names) without tools.
FACTUAL_CLAIM_RE = re.compile(
    r"(\d{1,2} [A-Z][a-z]{2}(?: \d{4})?|\d{1,2}[/:]\d{2}\s*(?:AM|PM|am|pm)|"
    r"(?:next |your )?(?:appointment|meeting|event)\b.*(?:at|on|:).*$|"
    r"(?:here (is|are)'?[s]?|it'?s|that'?s).*(?:appointment|meeting|event|flight))",
    re.IGNORECASE | re.MULTILINE,
)

FACTUAL_HALLUCINATION_RETRY_PROMPT = (
    "You answered a factual question about calendar events, emails, or external data WITHOUT calling any tool. "
    "This is a hallucination — you made up an answer from prior conversation context. Rules:\n"
    "- NEVER answer questions about appointments, schedules, emails, files, or search results from memory.\n"
    "- ALWAYS call the relevant tool FIRST (e.g. getCalendarEvents, listGoogleDocs) before answering.\n"
    "- Even if you discussed this earlier, always fetch live data.\n"
    "A tool call is required on this turn — you cannot reply with text only."
)

FACTUAL_HALLUCINATION_FAIL_MESSAGE = (
    "I can't verify that from real data right now — the tool call to check it didn't go through. "
    "Rather than guess, I'm telling you I don't actually know. Try again, or check it directly."
)

# ── Force-tool-first detection ───────────────────────────────────────────────
# For questions that need external, current, or verifiable facts we set
# tool_choice="required" on the FIRST turn so the model must consult a tool
# instead of answering (and fabricating) from memory. FACTUAL_QUERY_RE above
# already covers the calendar/email/file/search domains; these three add general
# world-knowledge questions (people, companies, prices, events, news). The
# hard-suppress guard prevents forcing on greetings, self/meta questions, and
# tasks that operate on content the user already pasted — where a forced web
# search would be wrong or annoying.
FORCE_TOOL_LOOKUP_RE = re.compile(
    r"\b("
    r"look (?:it|this|that)? ?up|search(?: for| online| the web)?|find out|google|"
    r"look into|check (?:online|the web)|"
    r"latest|current(?:ly)?|most recent|recently|right now|as of (?:today|now)|"
    r"up[- ]?to[- ]?date|today'?s|"
    r"news|headlines|weather|forecast|"
    r"price|prices|cost|costs|worth|market cap|share price|stock price|ticker|"
    r"exchange rate|conversion rate|revenue|valuation|net worth|population|"
    r"ceo|founder|founded|headquarters|hq|acquired|"
    r"phone number|contact (?:details|info)|opening hours"
    r")\b",
    re.IGNORECASE,
)
# Interrogative + a factual verb/attribute anywhere in the same clause
# ("who won ...", "when was ... founded", "how many people live in ...").
FORCE_TOOL_FACT_QUESTION_RE = re.compile(
    r"\b(who|what|when|where|which|whose|how many|how much|how old|how tall|how long|how far)\b"
    r"[^?.!\n]{0,60}?\b("
    r"won|wins?|discovered|invented|founded|created|wrote|written|authored|directed|produced|"
    r"released|launched|born|died|happened|occurred|acquired|merged|elected|appointed|"
    r"population|capital|located|headquartered|owns?|owned|president|prime minister|"
    r"costs?|priced?|worth|weighs?|revenue|valuation"
    r")\b",
    re.IGNORECASE,
)
# Interrogative immediately followed by a Capitalized proper-noun entity. Case
# sensitive on purpose — the capital letter is what signals a named entity, so
# "where is Berlin" fires but "where is it" does not.
FORCE_TOOL_ENTITY_RE = re.compile(
    r"\b(?:who|whose|when|where|which)\b[^?.!\n]{0,40}?\b[A-Z][A-Za-z0-9&.'\-]{2,}"
)
FORCE_TOOL_HARD_SUPPRESS_RE = re.compile(
    r"^\s*(hi|hello|hey|yo|thanks|thank you|thx|ok|okay|k|cool|nice|great|"
    r"good (?:job|morning|afternoon|evening)|well done|lol|haha|sure|yes|yeah|yep|no|nope|"
    r"got it|nvm|never mind|please|stop|wait|continue|go on|reset)\b"
    r"|\b(who are you|what are you|what can you do|what do you do|your name|about yourself|"
    r"how are you|how do you work|what did you (?:just )?(?:do|say|mean)|are you (?:able|there|ok|sure))\b"
    r"|\bthis (?:code|text|message|email|draft|snippet|paragraph|file|document|content|list|table)\b"
    r"|\bthe (?:above|following|below|previous|attached)\b",
    re.IGNORECASE,
)
# Compact tool set a forced GENERAL-KNOWLEDGE query is limited to, so forcing a
# tool call never balloons the prompt with 130+ tool schemas and never wastes
# the forced call on an irrelevant Drive search. Web search + fetch + RAG + python.
FORCE_TOOL_RESEARCH_SET: set[str] = {
    "ddg_search", "brave_web_search", "brave_local_search",
    "fetch_readable", "fetch_txt", "fetch_markdown", "fetch_html", "fetch_json",
    "fetch_youtube_transcript", "rag_query", "execute_python",
}

WRAP_UP_PROMPT = (
    "TOOL BUDGET EXHAUSTED. You may not make any more tool calls this turn. "
    "Write your final answer NOW using only the tool results already above. "
    "Summarize concretely what you found or did (names, values, paths, IDs). "
    "If something is incomplete, say exactly what is missing — do not pretend."
)
_OVERTHINKING_RETRY_PROMPT = (
    "You reasoned for too long without taking action. STOP THINKING and START ACTING. "
    "Close your reasoning block immediately and make a tool call NOW. "
    "If you need external information, call the relevant tool. If unsure what tool to use, call execute_python. "
    "Your visible content must be empty — only emit the tool_call XML block."
)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("carriertech_agent")


def should_disable_thinking(model_name: str | None) -> bool:
    # Dashboard runtime setting wins: "on" = keep reasoning, "off" = disable it.
    dash_mode = agent_dashboard.get("thinking")
    if dash_mode == "off":
        return True
    if dash_mode == "on":
        return False
    if DEFAULT_DISABLE_THINKING_MODE in {"1", "true", "yes", "on"}:
        return True
    if DEFAULT_DISABLE_THINKING_MODE in {"0", "false", "no", "off"}:
        return False
    if not model_name:
        return False
    return "qwen" in model_name.lower()


def request_needs_evidence(messages: list[dict[str, Any]]) -> bool:
    combined = "\n".join(str(message.get("content") or "") for message in messages if message.get("role") == "user")
    return bool(EVIDENCE_SENSITIVE_REQUEST_RE.search(combined))


def looks_like_unverified_completion(text: str) -> bool:
    return bool(UNVERIFIED_COMPLETION_RE.search(text))


def claims_upload_without_evidence(text: str, tool_log: list[dict[str, Any]]) -> bool:
    if not UPLOAD_CLAIM_RE.search(text):
        return False
    for entry in tool_log:
        tool = str(entry.get("tool", ""))
        if tool.lower() in {"uploadfile", "upload_file"} and not entry.get("error"):
            return False
    return True


_INLINE_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _scan_balanced_json(text: str) -> list[str]:
    """Return every balanced top-level {...} substring in text."""
    blobs: list[str] = []
    depth = 0
    start = -1
    in_str = False
    escape = False
    for i, ch in enumerate(text):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            continue
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start >= 0:
                blobs.append(text[start : i + 1])
                start = -1
    return blobs


def extract_inline_tool_call(content: str, known_tools: set[str]) -> tuple[str, dict[str, Any], str] | None:
    """Detect a JSON-shaped tool call embedded in the model's text reply.

    Returns (tool_name, arguments_dict, matched_blob) or None.
    """
    if not content or not known_tools:
        return None

    candidates: list[str] = []
    candidates.extend(_INLINE_FENCE_RE.findall(content))
    candidates.extend(_scan_balanced_json(content))

    seen: set[str] = set()
    for blob in candidates:
        if blob in seen:
            continue
        seen.add(blob)
        try:
            obj = json.loads(blob)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(obj, dict):
            continue
        name = obj.get("tool") or obj.get("name") or obj.get("function") or obj.get("tool_name")
        if isinstance(name, dict):
            name = name.get("name")
        if not isinstance(name, str) or name not in known_tools:
            continue
        args = obj.get("arguments")
        if args is None:
            args = obj.get("parameters") or obj.get("args") or obj.get("input") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (json.JSONDecodeError, ValueError):
                args = {"_raw": args}
        if not isinstance(args, dict):
            continue
        return name, args, blob
    return None


DUPLICATE_TOOL_RETRY_PROMPT = (
    "You just called the same tool with the same arguments again and got the same result. "
    "Repeating it will not produce new information. You MUST either:\n"
    "- Accept that the information is unavailable and move on, OR\n"
    "- Try a DIFFERENT query, tool, or approach.\n"
    "Do NOT call the same tool with the same arguments again."
)
# How many times the same tool+args combo is allowed before we intervene
_DUPLICATE_TOOL_CALL_THRESHOLD = 2

SCOPE_CREEP_RETRY_PROMPT = (
    "You are about to take an unrequested, risky or irreversible action (screenshot / restart / reboot). "
    "Stop and reconsider. Do NOT restart or reboot services, or take screenshots, unless the user "
    "explicitly asked for that. Proactive, non-destructive follow-through is encouraged, but unrequested "
    "destructive or disruptive actions are not. If the requested task is already complete, reply with a "
    "brief confirmation and stop."
)
# Detects genuinely risky / unrequested irreversible actions the model might add
# on its own. Keep this narrow: uploads and light verification are legitimate
# (rule 8 requires uploadFile for Drive; rule 9 encourages sanity-checking), so
# do NOT match those. Only block unrequested screenshots / restarts / reboots.
SCOPE_CREEP_TOOL_RE = re.compile(
    r"\b(screenshot|take_screenshot|restart|reboot)\b",
    re.IGNORECASE,
)

INLINE_TOOL_RETRY_PROMPT = (
    "Your previous reply contained a tool call written as plain text JSON inside the message. "
    "Do not do that. When you want to call a tool, emit it as a real tool_call only -- no narration, "
    "no markdown code fence, no JSON in the visible content. The visible content must be empty when "
    "calling a tool."
)

EXECPY_NETWORK_BLOCK_PROMPT = (
    "Your execute_python code keeps failing with network/DNS/SSL errors. Do NOT fetch URLs or scrape "
    "the web with execute_python — its network access is unreliable. execute_python has been disabled "
    "for the rest of this request. Use brave_web_search to find pages and the fetch tools "
    "(fetch_readable etc.) to read them instead."
)
# Signatures of hand-rolled networking failing inside execute_python. These come
# back as ordinary (non-error) tool results, so the unproductive-streak guard
# never sees them; match them explicitly.
EXECPY_NETWORK_ERROR_RE = re.compile(
    r"(urlopen error|Name or service not known|Temporary failure in name resolution|"
    r"No address associated with hostname|CERTIFICATE_VERIFY_FAILED|SSLError|"
    r"ConnectionError|Connection refused|Network is unreachable|"
    r"Failed to establish a new connection|getaddrinfo failed|"
    r"externally-managed-environment)"
)
# How many network-failing execute_python results before the tool is cut off.
_EXECPY_NETWORK_ERROR_THRESHOLD = 2


_XML_TOOL_CALL_RE = re.compile(
    r"<tool_call>\s*<function=([A-Za-z0-9_\-]+)\s*>(.*?)</function>\s*</tool_call>",
    re.DOTALL,
)
_XML_PARAM_RE = re.compile(
    r"<parameter=([A-Za-z0-9_\-]+)\s*>(.*?)</parameter>",
    re.DOTALL,
)


def extract_xml_tool_call(content: str, known_tools: set[str]) -> tuple[str, dict[str, Any], str] | None:
    """Parse the carriertech-qwen3.6 agentic template tool format:
        <tool_call><function=NAME><parameter=KEY>VAL</parameter>...</function></tool_call>
    """
    if not content or not known_tools:
        return None
    match = _XML_TOOL_CALL_RE.search(content)
    if not match:
        return None
    tool_name = match.group(1).strip()
    if tool_name not in known_tools:
        return None
    body = match.group(2)
    args: dict[str, Any] = {}
    for pmatch in _XML_PARAM_RE.finditer(body):
        key = pmatch.group(1).strip()
        raw_val = pmatch.group(2).strip()
        # Try to coerce values that look like JSON (numbers, booleans, objects, arrays)
        if raw_val and raw_val[0] in "{[\"" or raw_val in {"true", "false", "null"} or raw_val.lstrip("-").replace(".", "", 1).isdigit():
            try:
                args[key] = json.loads(raw_val)
                continue
            except (json.JSONDecodeError, ValueError):
                pass
        args[key] = raw_val
    return tool_name, args, match.group(0)


_TOOL_CALL_DECAY_THRESHOLD = 4
_TOOL_CALL_DECAY_REMINDER = (
    "REMINDER — you have access to these tools and MUST use them for factual queries: "
    "getCalendarEvents, listGoogleDocs, execute_python, fetch_readable, brave_web_search. "
    "Emit tool calls using the XML format: <tool_call>\n<function=NAME>\n<parameter=KEY>VALUE</parameter>\n</function>\n</tool_call>\n"
    "Do not answer questions about calendar, files, or external data without calling the relevant tool first."
)


# ── Dynamic tool selection ───────────────────────────────────────────────────
# When the tool registry is large (100+ tools), local models lose track of
# domain-specific tools buried among dozens of Drive/Docs/Sheets tools. These
# groups map conversation keywords to the tools that should be exposed. Core
# tools (python, search, fetch, rag) are ALWAYS included. Only groups whose
# keywords appear in the conversation are added, so a Gmail request gets 6
# Gmail tools + core instead of 136 tools where Gmail is invisible.
TOOL_CORE_ALWAYS: set[str] = {
    "execute_python", "render_pptx_slides",
    "ddg_search", "brave_web_search", "brave_local_search",
    "fetch_readable", "fetch_txt", "fetch_markdown", "fetch_html",
    "fetch_json", "fetch_youtube_transcript",
    "rag_query",
}

# (label, keywords, tool_names) — label is injected into the system prompt so
# the model KNOWS it has these tools (the root-cause fix for "no Gmail tool").
_TOOL_DOMAIN_GROUPS: list[tuple[str, set[str], set[str]]] = [
    (
        "Gmail (search_gmail, list_gmail_messages, read_gmail_message, create_gmail_draft, list_gmail_drafts)",
        {"gmail", "email", "e-mail", "inbox", "mail", "draft email", "sent mail", "reply to", "message from"},
        {"search_gmail", "list_gmail_messages", "read_gmail_message",
         "create_gmail_draft", "list_gmail_drafts", "delete_gmail_draft"},
    ),
    (
        "Calendar (getCalendarEvents, createCalendarEvent, search_calendar, list_calendar_events)",
        {"calendar", "event", "meeting", "appointment", "schedule", "reminder",
         "what's on", "what do i have", "what's next"},
        {"listCalendars", "getCalendarEvents", "getCalendarEvent",
         "createCalendarEvent", "updateCalendarEvent", "deleteCalendarEvent",
         "create_calendar_event", "list_calendar_events", "search_calendar"},
    ),
    (
        "Google Docs (getGoogleDocContent, updateGoogleDoc, createGoogleDoc, findAndReplaceInDoc)",
        {"document", "google doc", "googledoc", "docs.google", "find and replace",
         "write a doc", "create a doc", "edit the doc", "read the doc"},
        {"createGoogleDoc", "createDocFromHTML", "updateGoogleDoc", "insertText",
         "deleteRange", "readGoogleDoc", "readGoogleDocPaginated", "listDocumentTabs",
         "applyTextStyle", "applyParagraphStyle", "formatGoogleDocText",
         "formatGoogleDocParagraph", "createParagraphBullets", "findAndReplaceInDoc",
         "listComments", "getComment", "addComment", "replyToComment", "deleteComment",
         "getGoogleDocContent", "getGoogleDocContentPaginated", "getGoogleDocImage",
         "insertTable", "editTableCell", "insertImageFromUrl", "insertLocalImage",
         "listGoogleDocs", "getDocumentInfo", "addDocumentTab", "renameDocumentTab",
         "insertSmartChip", "readSmartChips", "createFootnote"},
    ),
    (
        "Google Sheets (getGoogleSheetContent, updateGoogleSheet, createGoogleSheet)",
        {"spreadsheet", "google sheet", "googlesheet", "excel", "worksheet",
         "a sheet", "the sheet", "in a sheet", "format cells", "data validation", "merge cells"},
        {"createGoogleSheet", "updateGoogleSheet", "getGoogleSheetContent",
         "formatGoogleSheetCells", "formatGoogleSheetText", "formatGoogleSheetNumbers",
         "setGoogleSheetBorders", "mergeGoogleSheetCells", "addGoogleSheetConditionalFormat",
         "getSpreadsheetInfo", "appendSpreadsheetRows", "addSpreadsheetSheet", "addSheet",
         "listSheets", "renameSheet", "deleteSheet", "addDataValidation", "protectRange",
         "addNamedRange", "listGoogleSheets", "setColumnWidth", "setRowHeight",
         "autoResizeColumns", "autoResizeRows", "hideSheetDimension", "showSheetDimension"},
    ),
    (
        "Google Slides (createGoogleSlides, getGoogleSlidesContent, updateGoogleSlides)",
        {"slides", "presentation", "powerpoint", "deck", "pptx", "slide deck"},
        {"createGoogleSlides", "updateGoogleSlides", "getGoogleSlidesContent",
         "formatGoogleSlidesText", "formatGoogleSlidesParagraph", "styleGoogleSlidesShape",
         "setGoogleSlidesBackground", "createGoogleSlidesTextBox", "createGoogleSlidesShape",
         "getGoogleSlidesSpeakerNotes", "updateGoogleSlidesSpeakerNotes", "deleteGoogleSlide",
         "duplicateSlide", "reorderSlides", "replaceAllTextInSlides", "exportSlideThumbnail",
         "insertSlidesImageFromUrl", "getSlideElementInfo", "moveSlideElement",
         "deleteSlideElement", "insertSlidesLocalImage"},
    ),
    (
        "Drive files (search, uploadFile, downloadFile, listFolder, shareFile)",
        {"google drive", "drive", "upload", "download", "folder", "pdf",
         "share file", "shared drive", "rename", "move file", "copy file",
         "text file", "convert pdf"},
        {"search", "createTextFile", "updateTextFile", "readTextFile", "createFolder",
         "listFolder", "listSharedDrives", "deleteItem", "renameItem", "moveItem",
         "copyFile", "uploadFile", "downloadFile", "convertPdfToGoogleDoc",
         "bulkConvertFolderPdfs", "uploadPdfWithSplit", "getRevisions", "restoreRevision",
         "createShortcut", "lockFile", "unlockFile", "listPermissions", "addPermission",
         "updatePermission", "removePermission", "shareFile", "manage_accounts",
         "authGetStatus", "authListScopes", "authTestFileAccess"},
    ),
]

# Minimal Drive tools included even when no domain keywords match, so the model
# can always search/list files if the user asks vaguely about "my files".
_TOOL_FALLBACK_BASIC: set[str] = {"search", "listFolder", "listGoogleDocs", "listGoogleSheets"}


def _count_consecutive_no_tool_assistant(turns: list[dict[str, Any]]) -> int:
    """Count consecutive assistant messages at the end of turns that have no tool calls."""
    count = 0
    for msg in reversed(turns):
        if msg.get("role") != "assistant":
            break
        tc = msg.get("tool_calls")
        if tc and isinstance(tc, list) and len(tc) > 0:
            break
        content = str(msg.get("content") or "")
        if _XML_TOOL_CALL_RE.search(content):
            break
        count += 1
    return count


def trim_degenerate_repetition(text: str, *, keep_repeats: int = 3) -> tuple[str, bool]:
    """Detect a runaway repetition loop at the tail of a model answer and truncate it.

    Looks for the shortest unit (1-64 chars, e.g. an emoji, word, or sentence)
    that repeats consecutively at the end of the text. Triggers only when the
    repeated span is long enough that it cannot be intentional formatting
    (markdown dividers, ellipses etc. stay untouched). Returns (text, trimmed).
    """
    stripped = text.rstrip()
    n = len(stripped)
    for unit_len in range(1, 65):
        if n < unit_len * 2:
            break
        unit = stripped[n - unit_len:]
        if not unit.strip():
            continue
        count = 1
        i = n - unit_len
        while i - unit_len >= 0 and stripped[i - unit_len:i] == unit:
            count += 1
            i -= unit_len
        span = count * unit_len
        # Runaway: either a huge repeated span, or an absurd repeat count.
        if (span >= 200 and count >= 10) or count >= 50:
            kept = stripped[: i + unit_len * min(count, keep_repeats)]
            return (
                kept.rstrip()
                + "\n\n[output truncated: runaway repetition detected and removed]",
                True,
            )
    return text, False


def parse_sse_json(raw: str) -> dict[str, Any]:
    for line in raw.splitlines():
        if line.startswith("data: "):
            return json.loads(line[6:])
    raise RuntimeError("SSE response did not contain a data payload")


def load_json_response(response: Any) -> dict[str, Any]:
    raw = response.read().decode("utf-8")
    content_type = response.headers.get("Content-Type", "")
    if "text/event-stream" in content_type:
        return parse_sse_json(raw)
    return json.loads(raw) if raw.strip() else {}


def http_json(
    url: str,
    *,
    method: str = "POST",
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: int | None = DEFAULT_TIMEOUT,
) -> tuple[dict[str, Any], dict[str, str]]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json, text/event-stream")
    if payload is not None:
        req.add_header("Content-Type", "application/json")
    if headers:
        for key, value in headers.items():
            req.add_header(key, value)

    try:
        with request.urlopen(req, timeout=timeout) as response:
            return load_json_response(response), dict(response.headers.items())
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} for {url}: {body}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"Failed to reach {url}: {exc}") from exc
    except TimeoutError as exc:
        raise RuntimeError(f"Timed out reaching {url} (limit {timeout}s)") from exc


class MCPClient:
    def __init__(self, url: str):
        self.url = url
        self.session_id: str | None = None
        self.request_id = 1

    def _rpc(self, method: str, params: dict[str, Any], *, notify: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            payload["id"] = self.request_id
            self.request_id += 1

        headers = {"mcp-session-id": self.session_id} if self.session_id else None
        try:
            response, response_headers = http_json(
                self.url,
                payload=payload,
                headers=headers,
                timeout=DEFAULT_TIMEOUT,
            )
        except RuntimeError as exc:
            # If upstream rejected an expired/missing session, drop it and reinitialize once.
            msg = str(exc)
            if self.session_id and ("session" in msg.lower() and ("expected initialize" in msg.lower() or "valid session" in msg.lower() or "HTTP 404" in msg or "HTTP 400" in msg)) and method not in ("initialize", "notifications/initialized"):
                log.warning("MCP %s: session %s rejected, reinitializing", self.url, self.session_id)
                self.session_id = None
                self.initialize()
                headers = {"mcp-session-id": self.session_id} if self.session_id else None
                response, response_headers = http_json(
                    self.url,
                    payload=payload,
                    headers=headers,
                    timeout=DEFAULT_TIMEOUT,
                )
            else:
                raise
        if not notify:
            session_id = response_headers.get("mcp-session-id") or response_headers.get("Mcp-Session-Id")
            if session_id:
                self.session_id = session_id
        return response

    def initialize(self) -> None:
        response = self._rpc(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "carriertech-agent", "version": "0.1.0"},
            },
        )
        if "error" in response:
            raise RuntimeError(f"MCP initialize failed for {self.url}: {response['error']}")
        self._rpc("notifications/initialized", {}, notify=True)

    def list_tools(self) -> list[dict[str, Any]]:
        response = self._rpc("tools/list", {})
        if "error" in response:
            raise RuntimeError(f"MCP tools/list failed for {self.url}: {response['error']}")
        result = response.get("result", {})
        return result.get("tools", []) if isinstance(result, dict) else []

    def call_tool(self, name: str, arguments: dict[str, Any]) -> str:
        response = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if "error" in response:
            return f"[tool error: {response['error']}]"
        result = response.get("result", {})
        content = result.get("content", []) if isinstance(result, dict) else []
        text_parts: list[str] = []
        for item in content if isinstance(content, list) else []:
            if isinstance(item, dict) and item.get("type") == "text":
                text_parts.append(str(item.get("text", "")))
        if text_parts:
            return "\n".join(part for part in text_parts if part)
        return json.dumps(result, ensure_ascii=True)


class CarrierTechAgent:
    def __init__(self, llama_base_url: str, model: str | None, mcp_urls: list[str]):
        self.llama_base_url = llama_base_url.rstrip("/")
        self.chat_url = f"{self.llama_base_url}/v1/chat/completions"
        self.models_url = f"{self.llama_base_url}/v1/models"
        self.props_url = f"{self.llama_base_url}/props"
        self.model = model or self._detect_default_model()
        # n_ctx may be unknown at boot if llama-server is still loading the model
        # (returns 503). Stays None until the first successful /props probe, then
        # is cached; _resolve_n_ctx() retries lazily so we don't lock in the
        # fallback budget just because the model wasn't ready at startup.
        self._n_ctx: int | None = self._detect_context_size()
        self.mcp_urls = mcp_urls
        self.clients: dict[str, MCPClient] = {}
        self.tool_router: dict[str, MCPClient] = {}
        self.tools: list[dict[str, Any]] = []
        self.load_tools()
        # Durable task-summary ledger (written after each task, recalled by the
        # framing phase and indexed into the RAG). Best-effort: never let a
        # ledger/storage failure break the agent itself.
        try:
            self.task_ledger = task_ledger.TaskLedger()
        except Exception as exc:
            log.warning("Task ledger unavailable; continuing without it: %s", exc)
            self.task_ledger = None

    def _detect_context_size(self) -> int | None:
        """Probe the server's context window. Returns None if not yet determinable
        (e.g. llama-server still loading the model), so the caller can retry."""
        if CONTEXT_TOKENS_OVERRIDE > 0:
            log.info("Context window pinned to %d tokens via env", CONTEXT_TOKENS_OVERRIDE)
            return CONTEXT_TOKENS_OVERRIDE
        try:
            response, _headers = http_json(self.props_url, method="GET", payload=None, timeout=30)
            # llama-server exposes n_ctx under default_generation_settings (and/or top-level).
            n_ctx = response.get("n_ctx")
            if not isinstance(n_ctx, int):
                gen = response.get("default_generation_settings") or {}
                n_ctx = gen.get("n_ctx")
            if isinstance(n_ctx, int) and n_ctx > 0:
                log.info("Detected llama-server context window: %d tokens", n_ctx)
                return n_ctx
        except Exception as exc:
            log.warning("Failed to detect context window from /props (will retry on use): %s", exc)
        return None

    def _resolve_n_ctx(self) -> int:
        """Return the cached context window, retrying detection if it wasn't ready
        at startup. Falls back to a safe 32768 only if detection keeps failing."""
        if self._n_ctx is None:
            self._n_ctx = self._detect_context_size()
        return self._n_ctx if self._n_ctx is not None else 32768

    def _detect_default_model(self) -> str | None:
        try:
            response, _headers = http_json(self.models_url, method="GET", payload=None, timeout=30)
        except Exception as exc:
            log.warning("Failed to detect default llama model: %s", exc)
            return None

        data = response.get("data")
        if isinstance(data, list) and data:
            first = data[0]
            if isinstance(first, dict):
                model_name = first.get("id")
                if isinstance(model_name, str) and model_name:
                    return model_name

        models = response.get("models")
        if isinstance(models, list) and models:
            first = models[0]
            if isinstance(first, dict):
                model_name = first.get("model") or first.get("name")
                if isinstance(model_name, str) and model_name:
                    return model_name

        return None

    def load_tools(self) -> None:
        self.clients.clear()
        self.tool_router.clear()
        self.tools.clear()

        for url in self.mcp_urls:
            client = MCPClient(url)
            try:
                client.initialize()
                for tool in client.list_tools():
                    name = tool.get("name", "")
                    if not name or name in self.tool_router:
                        continue
                    self.tool_router[name] = client
                    self.tools.append(
                        {
                            "type": "function",
                            "function": {
                                "name": name,
                                "description": tool.get("description", ""),
                                "parameters": tool.get("inputSchema", {"type": "object", "properties": {}}),
                            },
                        }
                    )
                self.clients[url] = client
                log.info("Loaded %d tool(s) from %s", len(client.list_tools()), url)
            except Exception as exc:
                log.warning("Skipping MCP %s: %s", url, exc)

        # Native subagent tool: always offered, never routed to an MCP client
        # (dispatched inline in the tool loop; see _run_delegate_task).
        if not any(t["function"]["name"] == DELEGATE_TASK_TOOL_NAME for t in self.tools):
            self.tools.append(DELEGATE_TASK_TOOL)

    def _select_relevant_tools(self, messages: list[dict[str, Any]]) -> tuple[list[str] | None, str]:
        """Pick only the tools whose domain keywords appear in the conversation.

        Returns (allowed_tool_names_or_None, system_prompt_summary).
        - allowed=None means "send all tools" (selection disabled or tool set small).
        - summary is injected into the system prompt so the model KNOWS which
          tools it has this turn (fixes the "no Gmail tool" hallucination).
        """
        if not agent_dashboard.get("dynamic_tool_selection"):
            return None, ""
        if len(self.tools) <= 20:
            return None, ""

        user_text = " ".join(
            str(m.get("content") or "")
            for m in messages
            if m.get("role") == "user"
        ).lower()

        allowed: set[str] = {t for t in TOOL_CORE_ALWAYS if t in self.tool_router}
        matched_labels: list[str] = []

        for label, keywords, tool_names in _TOOL_DOMAIN_GROUPS:
            if any(kw in user_text for kw in keywords):
                group_tools = {t for t in tool_names if t in self.tool_router}
                if group_tools:
                    allowed.update(group_tools)
                    matched_labels.append(label)

        if not matched_labels:
            allowed.update({t for t in _TOOL_FALLBACK_BASIC if t in self.tool_router})

        summary = ""
        if matched_labels:
            summary = (
                "AVAILABLE TOOLS THIS REQUEST: " + "; ".join(matched_labels)
                + ". Python (execute_python), web search (brave_web_search) and fetch "
                "tools are always available. Use these tools directly — do NOT say "
                "you lack access to something listed here."
            )

        log.info("Dynamic tool selection: %d/%d tools, matched: %s",
                 len(allowed), len(self.tools),
                 ", ".join(matched_labels) if matched_labels else "(core only)")
        return sorted(allowed), summary

    def _force_tool_first_category(self, text: str) -> str | None:
        """Decide whether the first turn MUST call a tool, and which tool family.

        Returns:
          "domain"   -> calendar/email/file/search query; keep whatever tools
                        dynamic selection already chose for it.
          "research" -> general world-knowledge query (person, company, price,
                        event, news); pin to FORCE_TOOL_RESEARCH_SET so the
                        forced call stays small and web-focused.
          None       -> do not force (greeting, self/meta, or a task that
                        operates on content the user already provided).
        """
        if not text or not isinstance(text, str):
            return None
        if FORCE_TOOL_HARD_SUPPRESS_RE.search(text):
            return None
        if FACTUAL_QUERY_RE.search(text):
            return "domain"
        if (
            FORCE_TOOL_LOOKUP_RE.search(text)
            or FORCE_TOOL_FACT_QUESTION_RE.search(text)
            or FORCE_TOOL_ENTITY_RE.search(text)
        ):
            return "research"
        return None

    def list_models(self) -> dict[str, Any]:
        response, _headers = http_json(self.models_url, method="GET", payload=None, timeout=30)
        return response

    def _prepare_turns(self, messages: list[dict[str, Any]], *, retry_for_invalid_tool_json: bool = False) -> list[dict[str, Any]]:
        system_prefix = TOOL_DISCIPLINE_SYSTEM_PROMPT
        if retry_for_invalid_tool_json:
            system_prefix = system_prefix + "\n\n" + TOOL_RETRY_SYSTEM_PROMPT

        turns: list[dict[str, Any]] = list(messages)
        # The chat template 400s on system messages that aren't the first turn
        # ("Unable to generate parser for this template"). Fold any mid-history
        # system message (e.g. tool-call notes from clients) into the previous
        # turn so no caller can poison the render.
        normalized: list[dict[str, Any]] = []
        for i, turn in enumerate(turns):
            if turn.get("role") == "system" and i > 0:
                note = str(turn.get("content") or "")
                if normalized and note:
                    prev = dict(normalized[-1])
                    prev_content = prev.get("content")
                    if isinstance(prev_content, list):
                        prev["content"] = prev_content + [{"type": "text", "text": note}]
                    else:
                        prev["content"] = str(prev_content or "") + "\n\n" + note
                    normalized[-1] = prev
                continue
            normalized.append(turn)
        turns = normalized
        if turns and turns[0].get("role") == "system":
            # Merge into the existing system message so the model never sees
            # more than one system turn (many chat templates reject duplicates).
            existing = turns[0].get("content") or ""
            merged = system_prefix + ("\n\n" + existing if existing else "")
            turns[0] = {**turns[0], "content": merged}
        else:
            turns.insert(0, {"role": "system", "content": system_prefix})
        return turns

    def _merge_system_instruction(self, turns: list[dict[str, Any]], instruction: str) -> None:
        if turns and turns[0].get("role") == "system":
            existing = turns[0].get("content") or ""
            if instruction not in existing:
                turns[0] = {**turns[0], "content": existing + "\n\n" + instruction}
            return
        turns.insert(0, {"role": "system", "content": instruction})

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        return int(len(text) / _CHARS_PER_TOKEN) + 1

    def _estimate_turns_tokens(self, turns: list[dict[str, Any]], *, include_tools: bool = True) -> int:
        """Rough token estimate for the messages plus the fixed tool-definition overhead."""
        total = 0
        for turn in turns:
            content = turn.get("content")
            if content:
                total += self._estimate_tokens(str(content))
            for call in turn.get("tool_calls") or []:
                fn = call.get("function", {})
                total += self._estimate_tokens(str(fn.get("name", "")) + str(fn.get("arguments", "")))
            if turn.get("reasoning_content"):
                total += self._estimate_tokens(str(turn["reasoning_content"]))
        # Tool schemas are resent on every request; count them once.
        if include_tools and self.tools:
            total += self._estimate_tokens(json.dumps(self.tools, default=str))
        return total

    def _compact_turns(self, turns: list[dict[str, Any]], reserved_output: int, *, aggressive: bool = False) -> bool:
        """Compact the oldest exchanges in place when nearing the context limit.

        Three escalating passes, always preserving the system turn and the most
        recent exchanges verbatim:
          1. Collapse old tool results into short placeholders (keeping the
             assistant's tool-call intent and a stub of the result).
          2. Stub oversized user/assistant history messages — caller-supplied
             conversation history can overflow n_ctx just as tool chains can.
          3. Drop the oldest middle exchanges wholesale, in blocks that keep
             tool-call/result pairing intact.
        With `aggressive` set (the overflow-retry path) the budget targets the
        full window instead of the soft-ratio budget. Returns True if it
        compacted anything.
        """
        n_ctx = self._resolve_n_ctx()
        if aggressive:
            budget = n_ctx - max(0, reserved_output) - CONTEXT_CLAMP_MARGIN
        else:
            budget = int((n_ctx - max(0, reserved_output)) * COMPACTION_TRIGGER_RATIO)
        estimate = self._estimate_turns_tokens(turns)
        log.info(
            "Context check: estimate=%d budget=%d n_ctx=%d reserved=%d turns=%d",
            estimate, budget, n_ctx, reserved_output, len(turns),
        )
        if estimate <= budget:
            return False

        # Preserve the system turn (index 0) and the last few turns verbatim.
        PRESERVE_TAIL = 6
        compacted_any = False

        def bounds() -> tuple[int, int]:
            start = 1 if turns and turns[0].get("role") == "system" else 0
            return start, max(start, len(turns) - PRESERVE_TAIL)

        # Pass 1: stub old tool results, oldest first.
        start, end = bounds()
        for i in range(start, end):
            turn = turns[i]
            if turn.get("role") != "tool":
                continue
            content = str(turn.get("content") or "")
            if len(content) <= 200:
                continue
            stub = content[:200].rstrip()
            turns[i] = {
                **turn,
                "content": f"{stub}\n[... earlier tool result compacted: {len(content):,} chars dropped to free context ...]",
            }
            compacted_any = True
            if self._estimate_turns_tokens(turns) <= budget:
                break

        # Pass 2: stub oversized caller-supplied history messages (user/assistant
        # prose; never tool-call turns — their structure must stay intact).
        if self._estimate_turns_tokens(turns) > budget:
            start, end = bounds()
            for i in range(start, end):
                turn = turns[i]
                if turn.get("role") not in ("user", "assistant") or turn.get("tool_calls"):
                    continue
                content = turn.get("content")
                if not isinstance(content, str) or len(content) <= 600:
                    continue
                stub = content[:400].rstrip()
                turns[i] = {
                    **turn,
                    "content": f"{stub}\n[... earlier history message compacted: {len(content):,} chars dropped to free context ...]",
                }
                compacted_any = True
                if self._estimate_turns_tokens(turns) <= budget:
                    break

        # Pass 3: still too big — drop the oldest middle exchanges wholesale.
        # An assistant turn carrying tool_calls is removed only together with
        # ALL of its tool-result turns (and never when those results reach into
        # the preserved tail), so no orphaned tool calls/results remain.
        while self._estimate_turns_tokens(turns) > budget:
            start, end = bounds()
            if start >= end:
                break
            first = turns[start]
            block_end = start + 1
            if first.get("role") == "assistant" and first.get("tool_calls"):
                probe = start + 1
                while probe < len(turns) and turns[probe].get("role") == "tool":
                    probe += 1
                if probe > end:
                    break
                block_end = probe
            del turns[start:block_end]
            compacted_any = True
            log.warning("Dropped %d oldest history turn(s) to fit context", block_end - start)

        if compacted_any:
            log.warning(
                "Compacted history to fit context (n_ctx=%d, reserved_output=%d, est=%d/%d budget)",
                n_ctx, reserved_output, self._estimate_turns_tokens(turns), budget,
            )
        return compacted_any

    def _llama_payload(self, turns: list[dict[str, Any]], incoming: dict[str, Any], *, disable_tools: bool = False, force_tools: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "messages": turns,
            "stream": False,
        }
        for key in ("max_tokens", "temperature", "top_p", "top_k", "min_p", "presence_penalty", "frequency_penalty", "repeat_penalty", "chat_template_kwargs"):
            if key in incoming:
                payload[key] = incoming[key]
        model = incoming.get("model") or self.model
        if model:
            payload["model"] = model
        default_max_tokens = int(agent_dashboard.get("default_max_tokens") or DEFAULT_MAX_TOKENS)
        if "max_tokens" not in payload and default_max_tokens > 0:
            payload["max_tokens"] = default_max_tokens
        # Sampling hygiene for EVERY request (not gated on thinking mode): the
        # server-launched DRY sampler (allowed-length 3 over the whole context)
        # makes it impossible to repeat any exact string twice — it mangles email
        # addresses, paths, and re-emitted text into typos and stemmed words.
        # Disable it per-request and soften the repeat penalty; degenerate loops
        # are handled by trim_degenerate_repetition and the duplicate-call guard.
        # Values are runtime-tunable from the /dashboard settings panel.
        payload.setdefault("dry_multiplier", float(agent_dashboard.get("dry_multiplier")))
        payload.setdefault("repeat_penalty", float(agent_dashboard.get("repeat_penalty")))
        payload.setdefault("repeat_last_n", 64)
        payload.setdefault("temperature", float(agent_dashboard.get("temperature")))
        # Nucleus/top-k floor is the main defence against fabrication: without it
        # vLLM samples with top_p=1.0 / top_k=-1 (the whole vocabulary), so the
        # low-probability tail — where invented names, dates, and links come from
        # — stays reachable on every token. Apply Qwen3's recommended sampling for
        # the active mode. setdefault means an explicit per-request value wins.
        if should_disable_thinking(model):
            payload["chat_template_kwargs"] = {"enable_thinking": False}
            # Qwen3 recommended sampling for non-thinking mode.
            qwen_defaults = {"top_p": 0.8, "top_k": 20, "min_p": 0}
        else:
            # Qwen3 recommended sampling for thinking mode (the default path).
            qwen_defaults = {"top_p": 0.95, "top_k": 20, "min_p": 0}
        for key, value in qwen_defaults.items():
            payload.setdefault(key, value)
        if self.tools and not disable_tools:
            tools = self.tools
            allowed = incoming.get("_allowed_tools")
            if allowed:
                allowed_set = set(allowed)
                filtered = [t for t in tools if t["function"]["name"] in allowed_set]
                if filtered:
                    tools = filtered
            blocked = incoming.get("_blocked_tools")
            if blocked:
                blocked_set = set(blocked)
                filtered = [t for t in tools if t["function"]["name"] not in blocked_set]
                # Fail open: never leave the model with zero tools mid-request.
                if filtered:
                    tools = filtered
            payload["tools"] = tools
            payload["tool_choice"] = "required" if force_tools else "auto"
        # vLLM hard-rejects prompt+max_tokens > n_ctx with HTTP 400 instead of
        # truncating, so never ask for more output than the window can hold.
        # The chars-based estimate can undercount dense text; _run_turn retries
        # once with the server's exact count if this clamp wasn't enough.
        max_tokens = int(payload.get("max_tokens") or 0)
        if max_tokens > 0:
            n_ctx = self._resolve_n_ctx()
            prompt_estimate = self._estimate_turns_tokens(turns, include_tools="tools" in payload)
            headroom = n_ctx - prompt_estimate - CONTEXT_CLAMP_MARGIN
            if headroom < max_tokens:
                clamped = max(headroom, MIN_OUTPUT_TOKENS)
                log.warning(
                    "Clamping max_tokens %d -> %d (prompt~%d of n_ctx=%d)",
                    max_tokens, clamped, prompt_estimate, n_ctx,
                )
                payload["max_tokens"] = clamped
        return payload

    @staticmethod
    def _parse_context_overflow(message: str) -> tuple[int, int] | None:
        """Extract (context_limit, prompt_tokens) from a vLLM/OpenAI-style
        'maximum context length' rejection. Returns None if it doesn't match."""
        limit = re.search(r"maximum context length is (\d+) tokens", message)
        prompt = re.search(r"(\d+) input tokens", message) or re.search(r"\((\d+) in the messages", message)
        if not limit or not prompt:
            return None
        return int(limit.group(1)), int(prompt.group(1))

    def _run_turn(self, turns: list[dict[str, Any]], incoming: dict[str, Any], *, disable_tools: bool = False, force_tools: bool = False) -> dict[str, Any]:
        payload = self._llama_payload(turns, incoming, disable_tools=disable_tools, force_tools=force_tools)
        started_at = time.monotonic()
        try:
            response, _headers = http_json(self.chat_url, payload=payload, timeout=DEFAULT_TIMEOUT)
        except TimeoutError as exc:
            elapsed = time.monotonic() - started_at
            limit_str = f"{DEFAULT_TIMEOUT}s" if DEFAULT_TIMEOUT else "none"
            raise RuntimeError(f"llama-server timed out after {elapsed:.1f}s (limit {limit_str})") from exc
        except RuntimeError as exc:
            # The proactive clamp works from a chars-based estimate that can
            # undercount; on a context-length rejection the server tells us
            # the exact prompt size, so refit max_tokens and retry once.
            overflow = self._parse_context_overflow(str(exc))
            if overflow is None:
                raise
            n_ctx, prompt_tokens = overflow
            retry_max = n_ctx - prompt_tokens - 64
            if retry_max < MIN_OUTPUT_TOKENS:
                # No room even for a minimal reply: shed history aggressively
                # and rebuild the payload instead of giving up immediately.
                log.warning(
                    "Prompt (%d tokens) fills the %d-token window; aggressively compacting history",
                    prompt_tokens, n_ctx,
                )
                self._compact_turns(turns, MIN_OUTPUT_TOKENS, aggressive=True)
                payload = self._llama_payload(turns, incoming, disable_tools=disable_tools, force_tools=force_tools)
            else:
                log.warning(
                    "Context overflow (prompt=%d, n_ctx=%d); retrying with max_tokens=%d (was %s)",
                    prompt_tokens, n_ctx, retry_max, payload.get("max_tokens"),
                )
                payload["max_tokens"] = retry_max
            try:
                response, _headers = http_json(self.chat_url, payload=payload, timeout=DEFAULT_TIMEOUT)
            except RuntimeError as retry_exc:
                if self._parse_context_overflow(str(retry_exc)) is None:
                    raise
                raise RuntimeError(
                    f"Prompt ({prompt_tokens} tokens) leaves no room for a reply "
                    f"in the {n_ctx}-token context window even after compacting history; "
                    "clear or shorten the conversation history"
                ) from retry_exc
        elapsed = time.monotonic() - started_at
        log.info("llama turn completed in %.1fs", elapsed)
        return response

    def _run_delegate_task(self, arguments: dict[str, Any]) -> str:
        """Run a subtask in a fresh context (subagent) and return only its result.

        The subagent gets the same MCP tools but none of the caller's history,
        and delegate_task itself is withheld so delegation cannot recurse. Large
        intermediate tool outputs stay in the subagent's context; only the
        condensed result enters the caller's window.
        """
        task = str(arguments.get("task") or "").strip()
        if not task:
            return "[delegate_task error: 'task' is required]"
        context = str(arguments.get("context") or "").strip()
        user_content = task if not context else f"{task}\n\nBackground/context:\n{context}"
        allowed = [name for name in self.tool_router if name != DELEGATE_TASK_TOOL_NAME]
        sub_incoming: dict[str, Any] = {
            "messages": [
                {"role": "system", "content": DELEGATE_SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            # _step skips the planner/orchestrator for the nested call; the
            # subagent runs the plain tool loop with a bounded budget.
            "_step": True,
            "_max_iterations": DELEGATE_MAX_ITERATIONS,
            "max_tokens": DELEGATE_MAX_TOKENS,
        }
        if allowed:
            sub_incoming["_allowed_tools"] = allowed
        try:
            response = self.chat_completions(sub_incoming)
        except Exception as exc:
            log.warning("delegate_task subagent failed: %s", exc)
            return f"[delegate_task error: {exc}]"
        message = (response.get("choices") or [{}])[0].get("message", {})
        content = str(message.get("content") or "").strip()
        return content or "[delegate_task returned no content]"

    def chat_completions(self, incoming: dict[str, Any]) -> dict[str, Any]:
        """Tracked entry point: registers the request with the dashboard, then
        delegates to the real loop in _chat_completions_impl."""
        request_id = uuid.uuid4().hex[:12]
        incoming["_rid"] = request_id
        messages = incoming.get("messages") or []
        preview = ""
        for m in reversed(messages if isinstance(messages, list) else []):
            if isinstance(m, dict) and m.get("role") == "user":
                c = m.get("content")
                preview = c if isinstance(c, str) else "[multimodal message]"
                break
        agent_dashboard.request_started(
            request_id,
            is_step=bool(incoming.get("_step")),
            nmsgs=len(messages) if isinstance(messages, list) else 0,
            preview=preview,
        )
        try:
            response = self._chat_completions_impl(incoming)
            agent_dashboard.request_finished(request_id, "ok")
            return response
        except Exception as exc:
            agent_dashboard.request_finished(request_id, f"error: {str(exc)[:120]}")
            raise

    def _chat_completions_impl(self, incoming: dict[str, Any]) -> dict[str, Any]:
        if incoming.get("stream"):
            raise ValueError("stream=true is not supported by carriertech_agent")
        if incoming.get("tools"):
            raise ValueError("client-supplied tools are not supported by carriertech_agent")

        messages = incoming.get("messages")
        if not isinstance(messages, list) or not messages:
            raise ValueError("messages must be a non-empty list")

        request_id = incoming.pop("_rid", None) or uuid.uuid4().hex[:12]
        tool_log: list[dict[str, Any]] = []
        log_transcript(
            "request",
            request_id=request_id,
            model=incoming.get("model") or self.model,
            messages=messages,
            params={k: v for k, v in incoming.items() if k != "messages"},
        )

        # Plan -> execute -> verify orchestration for multi-step requests.
        # Each step runs as a subagent in a fresh context (see task_orchestrator.py);
        # `_step` marks those recursive calls so they use the plain loop below.
        if not incoming.get("_step") and task_orchestrator.enabled() and self.tools:
            try:
                plan = task_orchestrator.make_plan(self, messages)
            except Exception as exc:
                log.warning("Planner failed; using direct loop: %s", exc)
                plan = {"mode": "direct"}
            if plan.get("mode") == "plan":
                log.info("Orchestrating %d-step plan for request %s", len(plan["steps"]), request_id)
                log_transcript("plan", request_id=request_id, plan=plan)
                try:
                    response = task_orchestrator.run(self, incoming, plan, request_id)
                    log_transcript(
                        "final_response",
                        request_id=request_id,
                        phase="orchestrator",
                        content=response["choices"][0]["message"]["content"],
                        tool_calls_made=len(response.get("tool_transcript") or []),
                        orchestrator=response.get("orchestrator"),
                    )
                    return response
                except Exception as exc:
                    log.exception("Orchestrator run failed; falling back to direct loop: %s", exc)

        # Dynamic tool selection: send only relevant tools instead of all 136.
        # Applied to the direct path only — orchestrator steps filter their own.
        _selected_tools, _tool_summary = self._select_relevant_tools(messages)
        if _selected_tools is not None and "_allowed_tools" not in incoming:
            incoming["_allowed_tools"] = _selected_tools

        # Three-phase attempt:
        #   phase 0: normal, tools enabled
        #   phase 1: tools enabled + corrective system prompt about valid JSON
        #   phase 2: tools fully disabled so the model is forced to return text
        for phase in (0, 1, 2):
            retry_for_invalid_tool_json = phase >= 1
            disable_tools = phase >= 2
            turns = self._prepare_turns(list(messages), retry_for_invalid_tool_json=retry_for_invalid_tool_json)
            # Detect tool-call decay: too many consecutive assistant turns without tools
            # means the model has locked into a text-only pattern. Inject a reminder.
            if (
                not disable_tools
                and self.tools
                and _count_consecutive_no_tool_assistant(turns) >= _TOOL_CALL_DECAY_THRESHOLD
            ):
                log.warning(
                    "Tool-call decay detected (%d consecutive no-tool turns); injecting reminder",
                    _count_consecutive_no_tool_assistant(turns),
                )
                self._merge_system_instruction(turns, _TOOL_CALL_DECAY_REMINDER)
            # Always inject current date — prevents model from using wrong dates in tool args
            _today_str = time.strftime("%Y-%m-%d (%A)")
            self._merge_system_instruction(
                turns,
                f"CURRENT DATE: {_today_str}. Use this date for any calendar or scheduling queries.",
            )
            # Inject the dynamic tool summary so the model KNOWS which tools it has
            # this turn (prevents the "I don't have a Gmail tool" hallucination).
            if _tool_summary:
                self._merge_system_instruction(turns, _tool_summary)
            # Force tool calls on turn 1 for factual queries — never allow text-only answers
            force_tools_next_turn = False
            if not disable_tools and self.tools:
                latest_user = ""
                for m in reversed(messages):
                    if m.get("role") == "user":
                        c = m.get("content")
                        # Only string content: a multimodal (image) message needs
                        # vision, not a forced web/tool call.
                        latest_user = c if isinstance(c, str) else ""
                        break
                _force_category = self._force_tool_first_category(latest_user)
                if _force_category:
                    force_tools_next_turn = True
                    if _force_category == "research":
                        # Pin the forced turn to the compact research toolset so it
                        # can't balloon context or be spent on an irrelevant Drive
                        # search — even if dynamic tool selection is turned off.
                        research = sorted(
                            t for t in FORCE_TOOL_RESEARCH_SET if t in self.tool_router
                        )
                        if research:
                            incoming["_allowed_tools"] = research
                    log.info("Forcing tool call on first turn (%s query)", _force_category)
            evidence_retry_used = False
            upload_retry_used = False
            false_completion_retry_used = False
            factual_hallucination_retry_used = False
            overthinking_retry_used = False
            narration_retry_used = 0
            tool_calls_made = 0
            # Early-abort streak: consecutive iterations whose tool calls ALL failed.
            _unproductive_streak = 0
            _tool_call_counts: dict[str, int] = {}
            # execute_python results showing hand-rolled networking failures
            # (DNS/SSL/pip). After a couple, the tool is removed for this request
            # so the model falls back to brave_web_search/fetch instead of
            # burning the budget rewriting scrapers.
            _execpy_net_errors = 0
            max_iterations = int(
                incoming.get("_max_iterations")
                or agent_dashboard.get("max_tool_iterations")
                or MAX_TOOL_ITERATIONS
            )
            try:
                for _iteration in range(max_iterations):
                    # Snapshot tool_log length so the early-abort check can tell
                    # whether THIS iteration produced any successful tool call.
                    _iter_log_start = len(tool_log)
                    # On the last allowed iteration, cut off tools and force the model
                    # to write a final answer from the results it already has — never
                    # throw away a full tool run with "[max iterations reached]".
                    last_iteration = _iteration == max_iterations - 1
                    if last_iteration and not disable_tools and self.tools and tool_calls_made > 0:
                        log.warning("Tool budget exhausted (%d); forcing wrap-up answer", max_iterations)
                        self._merge_system_instruction(turns, WRAP_UP_PROMPT)
                    wrap_up = last_iteration and tool_calls_made > 0
                    # Cap output on turns where the model should be calling tools — prevents
                    # runaway 16K-token text dumps instead of compact XML tool calls.
                    # After tools have been called, allow full length for the final answer.
                    turn_incoming = dict(incoming)
                    if not disable_tools and self.tools and tool_calls_made == 0:
                        turn_incoming.setdefault("max_tokens", 512)
                    # Compact accumulated tool history before it overflows n_ctx.
                    reserved_output = int(turn_incoming.get("max_tokens", DEFAULT_MAX_TOKENS) or 0)
                    self._compact_turns(turns, reserved_output)
                    agent_dashboard.request_update(
                        request_id,
                        ctx_estimate=self._estimate_turns_tokens(turns),
                        n_ctx=self._resolve_n_ctx(),
                        tool_calls=tool_calls_made,
                        phase=phase,
                    )
                    response = self._run_turn(
                        turns,
                        turn_incoming,
                        disable_tools=disable_tools or wrap_up,
                        force_tools=force_tools_next_turn and not wrap_up,
                    )
                    force_tools_next_turn = False
                    choices = response.get("choices", [])
                    if not choices:
                        raise RuntimeError(f"Unexpected llama response: {response}")
                    message = choices[0].get("message", {})
                    log_transcript(
                        "llm_response",
                        request_id=request_id,
                        phase=phase,
                        content=message.get("content") or "",
                        reasoning_content=message.get("reasoning_content") or "",
                        tool_calls=message.get("tool_calls") or [],
                        usage=response.get("usage"),
                        finish_reason=choices[0].get("finish_reason"),
                    )
                    tool_calls = message.get("tool_calls") or []
                    if not tool_calls and not disable_tools:
                        # Salvage: model emitted a tool call as plain text in `content`.
                        # Try the carriertech-qwen3.6 XML format first, then JSON.
                        content_str = str(message.get("content") or "")
                        known_tool_names = {t["function"]["name"] for t in self.tools}
                        salvaged = extract_xml_tool_call(content_str, known_tool_names)
                        if salvaged is None:
                            salvaged = extract_inline_tool_call(content_str, known_tool_names)
                        if salvaged is not None:
                            tool_name, tool_args, matched_blob = salvaged
                            log.warning(
                                "Salvaging inline tool call from content: %s",
                                tool_name,
                            )
                            tool_calls = [
                                {
                                    "id": f"call_{uuid.uuid4().hex[:12]}",
                                    "type": "function",
                                    "function": {
                                        "name": tool_name,
                                        "arguments": json.dumps(tool_args),
                                    },
                                }
                            ]
                            # Strip the JSON blob (and its fence) from the visible content
                            cleaned_content = content_str.replace(f"```json\n{matched_blob}\n```", "")
                            cleaned_content = cleaned_content.replace(f"```\n{matched_blob}\n```", "")
                            cleaned_content = cleaned_content.replace(matched_blob, "")
                            message = {**message, "content": cleaned_content.strip(), "tool_calls": tool_calls}
                            self._merge_system_instruction(turns, INLINE_TOOL_RETRY_PROMPT)
                    if not tool_calls:
                        content = str(message.get("content") or "")
                        if NARRATION_RE.match(content):
                            if narration_retry_used < 3:
                                log.warning(
                                    "Retrying response: model narrated instead of calling a tool (attempt %d)",
                                    narration_retry_used + 1,
                                )
                                prompt = (
                                    NARRATION_RETRY_PROMPT_STRONG
                                    if narration_retry_used >= 1
                                    else NARRATION_RETRY_PROMPT
                                )
                                self._merge_system_instruction(turns, prompt)
                                narration_retry_used += 1
                                continue
                            # Exhausted: replace narration with hard error so it doesn't get
                            # stored back into the caller's history as yet another "Let me…".
                            log.error("Narration retries exhausted; returning error to caller")
                            content = NARRATION_FAIL_MESSAGE
                            message = {**message, "content": content}
                            try:
                                response["choices"][0]["message"]["content"] = content
                            except Exception:
                                pass
                            # fall through to final_response logging below
                        # Overthinking guard: model reasoned extensively but never called a tool
                        _reasoning_len = len(str(message.get("reasoning_content", "")))
                        if (
                            not disable_tools
                            and self.tools
                            and tool_calls_made == 0
                            and _reasoning_len > int(agent_dashboard.get("overthinking_chars"))
                            and not overthinking_retry_used
                        ):
                            log.warning(
                                "Overthinking detected (%d reasoning chars, no tool call); injecting action prompt",
                                _reasoning_len,
                            )
                            self._merge_system_instruction(turns, _OVERTHINKING_RETRY_PROMPT)
                            overthinking_retry_used = True
                            continue
                        if (
                            not evidence_retry_used
                            and tool_calls_made == 0
                            and request_needs_evidence(messages)
                            and looks_like_unverified_completion(content)
                        ):
                            log.warning("Retrying response after unsupported completion claim without tool evidence")
                            self._merge_system_instruction(turns, EVIDENCE_REQUIRED_RETRY_PROMPT)
                            evidence_retry_used = True
                            continue
                        if (
                            not upload_retry_used
                            and claims_upload_without_evidence(content, tool_log)
                        ):
                            log.warning("Retrying response: model claimed Drive upload without calling uploadFile")
                            self._merge_system_instruction(turns, UPLOAD_VERIFICATION_RETRY_PROMPT)
                            upload_retry_used = True
                            continue
                        if (
                            not false_completion_retry_used
                            and tool_calls_made == 0
                            and (FALSE_CODING_COMPLETION_RE.match(content) or FABRICATED_TEST_RE.search(content))
                        ):
                            log.warning("Retrying response: model claimed coding completion or fabricated test results without any tool calls")
                            self._merge_system_instruction(turns, FALSE_CODING_COMPLETION_RETRY_PROMPT)
                            false_completion_retry_used = True
                            continue
                        # Catch factual answers (calendar/email/search) given without tool calls
                        # Only check the LATEST user message — don't let old queries poison future turns
                        _latest_user_text = ""
                        for _m in reversed(messages):
                            if _m.get("role") == "user":
                                _latest_user_text = str(_m.get("content", ""))
                                break
                        is_factual_hallucination = (
                            tool_calls_made == 0
                            and FACTUAL_QUERY_RE.search(_latest_user_text)
                            and FACTUAL_CLAIM_RE.search(content)
                        )
                        if is_factual_hallucination and not factual_hallucination_retry_used:
                            log.warning("Retrying response: model gave a factual answer about calendar/email without calling tools (forcing tool use)")
                            self._merge_system_instruction(turns, FACTUAL_HALLUCINATION_RETRY_PROMPT)
                            factual_hallucination_retry_used = True
                            force_tools_next_turn = True
                            continue
                        if is_factual_hallucination and factual_hallucination_retry_used:
                            # Forced retry still produced an unverified factual claim with no tool
                            # call -- refuse to pass along a second hallucination as fact.
                            log.error("Factual hallucination persisted after forced tool retry; returning honest failure")
                            content = FACTUAL_HALLUCINATION_FAIL_MESSAGE
                            message = {**message, "content": content}
                            try:
                                response["choices"][0]["message"]["content"] = content
                            except Exception:
                                pass
                        # Degenerate-repetition guard: the model can lock into emitting the
                        # same token/phrase until max_tokens. Trim the loop so it never
                        # reaches the user or gets stored back into conversation history.
                        content, _rep_trimmed = trim_degenerate_repetition(content)
                        if _rep_trimmed:
                            log.warning(
                                "Trimmed runaway repetition loop from final answer (finish_reason=%s, %d chars kept)",
                                choices[0].get("finish_reason"), len(content),
                            )
                            message = {**message, "content": content}
                            try:
                                response["choices"][0]["message"]["content"] = content
                            except Exception:
                                pass
                        log_transcript(
                            "final_response",
                            request_id=request_id,
                            phase=phase,
                            content=content,
                            tool_calls_made=tool_calls_made,
                        )
                        response["tool_transcript"] = tool_log
                        return response

                    tool_calls_made += len(tool_calls)
                    finish_reason = choices[0].get("finish_reason")

                    # Scope-creep guard: if the model is calling tools that were never asked for
                    # (screenshots, uploads, server restarts to "verify"), stop it and redirect.
                    if not false_completion_retry_used:
                        for tc in tool_calls:
                            tc_name = tc.get("function", {}).get("name", "")
                            if SCOPE_CREEP_TOOL_RE.search(tc_name):
                                log.warning(
                                    "Scope-creep detected: model invoked out-of-scope tool %r; injecting correction",
                                    tc_name,
                                )
                                self._merge_system_instruction(turns, SCOPE_CREEP_RETRY_PROMPT)
                                false_completion_retry_used = True
                                break

                    # Strip narration from intermediate assistant content -- keep the tool call,
                    # blank the prose so it doesn't pollute the visible UI or future history.
                    raw_content = message.get("content") or ""
                    if raw_content and NARRATION_RE.match(str(raw_content)):
                        log.info("Stripping narration from tool-call turn: %r", str(raw_content)[:80])
                        message = {**message, "content": ""}
                    elif raw_content:
                        _trimmed_content, _rep_trimmed = trim_degenerate_repetition(str(raw_content))
                        if _rep_trimmed:
                            log.warning("Trimmed runaway repetition loop from tool-call turn content")
                            message = {**message, "content": _trimmed_content}

                    assistant_turn: dict[str, Any] = {
                        "role": "assistant",
                        "content": message.get("content") or "",
                        "tool_calls": tool_calls,
                    }
                    if message.get("reasoning_content"):
                        assistant_turn["reasoning_content"] = message["reasoning_content"]
                    turns.append(assistant_turn)

                    for tool_call in tool_calls:
                        function = tool_call.get("function", {})
                        tool_name = function.get("name", "")
                        raw_args = function.get("arguments", "{}")
                        truncated = False
                        try:
                            arguments = json.loads(raw_args)
                        except json.JSONDecodeError:
                            arguments = {}
                            truncated = finish_reason == "length" or (
                                isinstance(raw_args, str) and len(raw_args) > 100
                            )

                        if truncated:
                            log.warning(
                                "Tool call args for %s were truncated (finish_reason=%s, %d chars) -- skipping dispatch and asking model to chunk",
                                tool_name,
                                finish_reason,
                                len(raw_args) if isinstance(raw_args, str) else 0,
                            )
                            result = (
                                "[tool call rejected: arguments were truncated mid-JSON because the code "
                                "was too long for one call. Write files in smaller chunks using open(path, 'a') "
                                "to append, and keep each execute_python `code` under ~2000 characters.]"
                            )
                            log_transcript(
                                "tool_call",
                                request_id=request_id,
                                phase=phase,
                                tool=tool_name,
                                arguments={},
                                error="truncated_arguments",
                                raw_args_length=len(raw_args) if isinstance(raw_args, str) else 0,
                            )
                            tool_log.append({"tool": tool_name, "arguments": {}, "result": result, "error": "truncated_arguments"})
                            turns.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": tool_call.get("id", ""),
                                    "content": result,
                                }
                            )
                            continue

                        # Duplicate call detection: same tool + same args = infinite loop guard
                        _call_key = f"{tool_name}:{raw_args}"
                        _tool_call_counts[_call_key] = _tool_call_counts.get(_call_key, 0) + 1
                        if _tool_call_counts[_call_key] > _DUPLICATE_TOOL_CALL_THRESHOLD:
                            log.warning(
                                "Duplicate tool call detected for %s (count=%d); injecting redirect prompt",
                                tool_name, _tool_call_counts[_call_key],
                            )
                            self._merge_system_instruction(turns, DUPLICATE_TOOL_RETRY_PROMPT)
                            result = (
                                f"[duplicate call blocked: you have called {tool_name} with these exact arguments "
                                f"{_tool_call_counts[_call_key]} times and received the same result each time. "
                                "Move on — try a different approach or accept the information is unavailable.]"
                            )
                            tool_log.append({"tool": tool_name, "arguments": arguments, "result": result, "error": "duplicate_call"})
                            turns.append({"role": "tool", "tool_call_id": tool_call.get("id", ""), "content": result})
                            continue

                        client = self.tool_router.get(tool_name)
                        if tool_name == DELEGATE_TASK_TOOL_NAME:
                            log.info("tool call -> delegate_task (subagent, fresh context)")
                            tool_started = time.monotonic()
                            result = self._run_delegate_task(arguments)
                            log.info(
                                "tool call done <- delegate_task (%.1fs, %d chars)",
                                time.monotonic() - tool_started,
                                len(result),
                            )
                            log_transcript(
                                "tool_call",
                                request_id=request_id,
                                phase=phase,
                                tool=tool_name,
                                arguments=arguments,
                                result=result,
                            )
                            tool_log.append({"tool": tool_name, "arguments": arguments, "result": result})
                        elif client is None:
                            log.warning("Model requested unknown tool: %s", tool_name)
                            result = f"[unknown tool: {tool_name}]"
                            log_transcript(
                                "tool_call",
                                request_id=request_id,
                                phase=phase,
                                tool=tool_name,
                                arguments=arguments,
                                error="unknown tool",
                            )
                            tool_log.append({"tool": tool_name, "arguments": arguments, "result": result, "error": "unknown_tool"})
                        else:
                            arg_preview = raw_args if isinstance(raw_args, str) else json.dumps(raw_args)
                            if len(arg_preview) > 200:
                                arg_preview = arg_preview[:197] + "..."
                            tool_started = time.monotonic()
                            log.info("tool call -> %s args=%s", tool_name, arg_preview)
                            result = client.call_tool(tool_name, arguments)
                            elapsed_tool = time.monotonic() - tool_started
                            log.info(
                                "tool call done <- %s (%.1fs, %d chars)",
                                tool_name,
                                elapsed_tool,
                                len(result) if isinstance(result, str) else 0,
                            )
                            log_transcript(
                                "tool_call",
                                request_id=request_id,
                                phase=phase,
                                tool=tool_name,
                                arguments=arguments,
                                elapsed_s=round(elapsed_tool, 3),
                                result=result if isinstance(result, str) else str(result),
                            )
                            tool_log.append({"tool": tool_name, "arguments": arguments, "result": result if isinstance(result, str) else str(result)})

                            if (
                                tool_name == "execute_python"
                                and isinstance(result, str)
                                and EXECPY_NETWORK_ERROR_RE.search(result)
                            ):
                                _execpy_net_errors += 1
                                if _execpy_net_errors >= _EXECPY_NETWORK_ERROR_THRESHOLD:
                                    blocked = set(incoming.get("_blocked_tools") or ())
                                    if "execute_python" not in blocked:
                                        log.warning(
                                            "Blocking execute_python for the rest of this request "
                                            "after %d network-failing calls",
                                            _execpy_net_errors,
                                        )
                                        blocked.add("execute_python")
                                        incoming["_blocked_tools"] = sorted(blocked)
                                        self._merge_system_instruction(turns, EXECPY_NETWORK_BLOCK_PROMPT)

                        # Cap tool result size before injecting into history.
                        # 1.8MB base64 blobs from file-sharing MCPs etc. will blow context otherwise.
                        result_for_turn = result if isinstance(result, str) else str(result)
                        if len(result_for_turn) > TOOL_RESULT_MAX_CHARS:
                            head = result_for_turn[:TOOL_RESULT_MAX_CHARS // 2]
                            tail = result_for_turn[-2000:]
                            truncated_msg = (
                                f"\n\n[... tool result truncated: {len(result_for_turn):,} chars total, "
                                f"showing first {TOOL_RESULT_MAX_CHARS // 2} + last 2000 ...]\n\n"
                            )
                            result_for_turn = head + truncated_msg + tail
                            log.warning(
                                "Truncated %s result from %d to %d chars",
                                tool_name, len(result) if isinstance(result, str) else 0, len(result_for_turn),
                            )

                        turns.append(
                            {
                                "role": "tool",
                                "tool_call_id": tool_call.get("id", ""),
                                "content": result_for_turn,
                            }
                        )
                    # Early-abort guard: if this iteration made at least one tool
                    # call and every one of them failed (error/duplicate/unknown),
                    # count it as unproductive. After a streak of such iterations
                    # the job is stuck — bail with an honest summary instead of
                    # grinding to the (now high) iteration ceiling. A productive
                    # iteration (any successful call) resets the streak to 0.
                    _iter_new = tool_log[_iter_log_start:]
                    if _iter_new and all(isinstance(e, dict) and e.get("error") for e in _iter_new):
                        _unproductive_streak += 1
                    else:
                        _unproductive_streak = 0
                    if _unproductive_streak >= _EARLY_ABORT_STREAK:
                        log.warning(
                            "Early-abort: %d consecutive iterations made no successful tool call; "
                            "stopping before ceiling %d",
                            _unproductive_streak, max_iterations,
                        )
                        self._merge_system_instruction(turns, WRAP_UP_PROMPT)
                        _abort_content = ""
                        try:
                            _abort_resp = self._run_turn(turns, turn_incoming, disable_tools=True)
                            _abort_msg = (_abort_resp.get("choices") or [{}])[0].get("message", {})
                            _abort_content = str(_abort_msg.get("content") or "").strip()
                        except Exception as exc:
                            log.warning("Early-abort summary turn failed: %s", exc)
                        if not _abort_content:
                            _abort_content = (
                                f"[Early abort: the last {_unproductive_streak} steps made no progress "
                                f"(tool calls kept failing or repeating). I stopped at step "
                                f"{tool_calls_made} of the {max_iterations}-step ceiling rather than "
                                "grinding. Tell me how to proceed or refine the request.]"
                            )
                        log_transcript(
                            "final_response", request_id=request_id, phase=phase,
                            content=_abort_content, tool_calls_made=tool_calls_made,
                            early_abort=True, unproductive_streak=_unproductive_streak,
                        )
                        return {
                            "id": f"chatcmpl-{uuid.uuid4().hex}",
                            "object": "chat.completion",
                            "created": int(time.time()),
                            "model": incoming.get("model") or self.model or "carriertech-agent",
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {"role": "assistant", "content": _abort_content},
                                    "finish_reason": "stop",
                                }
                            ],
                            "tool_transcript": tool_log,
                        }
            except RuntimeError as exc:
                if phase < 2 and TOOL_JSON_PARSE_ERROR in str(exc):
                    log.warning(
                        "Retrying request after invalid tool-call JSON from llama-server (phase %d)",
                        phase,
                    )
                    continue
                raise
            # Inner loop exhausted without returning: we hit MAX_TOOL_ITERATIONS while
            # the model was still happily making tool calls. Do NOT slide into the next
            # phase (that would disable tools and force a text dump). Instead, return
            # the last response with a clear note so the conversation can continue.
            log.warning(
                "Exhausted max_iterations=%d in phase %d while tool calls were still active; returning last response",
                max_iterations,
                phase,
            )
            log_transcript(
                "final_response",
                request_id=request_id,
                phase=phase,
                content="[max tool iterations reached without final answer]",
                tool_calls_made=tool_calls_made,
            )
            created = int(time.time())
            model_name = incoming.get("model") or self.model or "carriertech-agent"
            return {
                "id": f"chatcmpl-{uuid.uuid4().hex}",
                "object": "chat.completion",
                "created": created,
                "model": model_name,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": (
                                f"[Reached the {max_iterations}-step tool-call budget for this turn. "
                                "Ask me to continue and I'll pick up where I left off.]"
                            ),
                        },
                        "finish_reason": "length",
                    }
                ],
                "tool_transcript": tool_log,
            }

        created = int(time.time())
        model = incoming.get("model") or self.model or "carriertech-agent"
        return {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": created,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "[max tool iterations reached]"},
                    "finish_reason": "stop",
                }
            ],
            "tool_transcript": tool_log,
        }

    def register_mcp(self, url: str) -> dict[str, Any]:
        """Connect to a new MCP server and merge its tools into the live tool set.

        Safe to call at any time. If the URL is already registered the server is
        re-initialised so newly added tools are picked up. Returns the updated
        health dict or raises on failure.
        """
        client = MCPClient(url)
        client.initialize()
        tools = client.list_tools()
        added: list[str] = []
        for tool in tools:
            name = tool.get("name", "")
            if not name:
                continue
            self.tool_router[name] = client
            # Replace existing entry if already present, else append
            self.tools = [t for t in self.tools if t["function"]["name"] != name]
            self.tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": tool.get("description", ""),
                        "parameters": tool.get("inputSchema", {"type": "object", "properties": {}}),
                    },
                }
            )
            added.append(name)
        self.clients[url] = client
        if url not in self.mcp_urls:
            self.mcp_urls.append(url)
        log.info("register_mcp: %s added tools: %s", url, added)
        return {**self.health(), "added_tools": added}

    def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "model": self.model,
            "n_ctx": self._n_ctx,
            "llama_base_url": self.llama_base_url,
            "mcp_urls": self.mcp_urls,
            "tool_count": len(self.tools),
            "tool_names": [tool["function"]["name"] for tool in self.tools],
        }


class CarrierTechAgentHandler(BaseHTTPRequestHandler):
    agent: CarrierTechAgent

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._json_response(200, self.agent.health())
            return
        if self.path == "/dashboard" or self.path == "/dashboard/":
            encoded = agent_dashboard.DASHBOARD_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)
            return
        if self.path == "/dashboard/data":
            try:
                self._json_response(200, agent_dashboard.snapshot(self.agent.health()))
            except Exception as exc:
                self._json_response(500, {"error": str(exc)})
            return
        if self.path == "/v1/models":
            try:
                self._json_response(200, self.agent.list_models())
            except Exception as exc:
                self._json_response(502, {"error": str(exc)})
            return
        if self.path == "/restart":
            # Replace the process in-place so the parent (bash stack) never sees a child death.
            self._json_response(200, {"ok": True, "msg": "restarting agent process"})
            def _do_restart() -> None:
                import time as _t
                _t.sleep(0.3)   # let the HTTP response flush
                os.execv(sys.executable, [sys.executable] + sys.argv)
            threading.Thread(target=_do_restart, daemon=True).start()
            return
        self._json_response(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path == "/dashboard/settings":
            try:
                body = self._read_json_body()
                self._json_response(200, agent_dashboard.update_settings(body))
            except Exception as exc:
                self._json_response(400, {"error": str(exc)})
            return
        if self.path == "/reload-tools":
            try:
                self.agent.load_tools()
                self._json_response(200, self.agent.health())
            except Exception as exc:
                self._json_response(500, {"error": str(exc)})
            return
        if self.path == "/register-mcp":
            try:
                body = self._read_json_body()
                url = body.get("url", "").strip()
                if not url:
                    self._json_response(400, {"error": "'url' field required"})
                    return
                result = self.agent.register_mcp(url)
                self._json_response(200, result)
            except Exception as exc:
                self._json_response(500, {"error": str(exc)})
            return
        if self.path != "/v1/chat/completions":
            self._json_response(404, {"error": "not found"})
            return

        try:
            payload = self._read_json_body()
            response = self.agent.chat_completions(payload)
            self._json_response(200, response)
        except ValueError as exc:
            self._json_response(400, {"error": str(exc)})
        except Exception as exc:
            self._json_response(502, {"error": str(exc)})

    def _read_json_body(self) -> dict[str, Any]:
        content_length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(content_length) if content_length else b"{}"
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("request body must be a JSON object")
        return data

    def _json_response(self, status: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format: str, *args: object) -> None:
        return


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="CarrierTech MCP-aware chat proxy for llama-server")
    parser.add_argument("--host", default=os.environ.get("CARRIERTECH_AGENT_HOST", DEFAULT_HOST))
    parser.add_argument("--port", type=int, default=int(os.environ.get("CARRIERTECH_AGENT_PORT", str(DEFAULT_PORT))))
    parser.add_argument("--llama-base-url", default=os.environ.get("LLAMA_BASE_URL", DEFAULT_LLAMA_BASE_URL))
    parser.add_argument("--model", default=os.environ.get("LLAMA_MODEL"))
    parser.add_argument("--mcp-url", dest="mcp_urls", action="append", default=[])
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    env_urls = os.environ.get("MCP_SERVER_URLS", "")
    if env_urls:
        args.mcp_urls.extend(url.strip() for url in env_urls.split(",") if url.strip())

    deduped_urls: list[str] = []
    for url in args.mcp_urls:
        if url not in deduped_urls:
            deduped_urls.append(url)

    agent_dashboard.install_log_handler()
    CarrierTechAgentHandler.agent = CarrierTechAgent(args.llama_base_url, args.model, deduped_urls)
    server = ThreadingHTTPServer((args.host, args.port), CarrierTechAgentHandler)
    log.info("carriertech_agent listening on http://%s:%s", args.host, args.port)
    log.info("llama-server target: %s", CarrierTechAgentHandler.agent.llama_base_url)
    log.info("loaded %d MCP tool(s)", len(CarrierTechAgentHandler.agent.tools))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()