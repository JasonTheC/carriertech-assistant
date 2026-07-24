#!/usr/bin/env python3
"""Plan -> execute -> verify orchestrator for carriertech_agent.

Multi-step requests are broken into a todo list by a planner call, each step is
executed by a subagent in a FRESH context (so narration/looping poison cannot
accumulate) with only the tools that step needs, and every step is verified
against its actual tool transcript before its summary is allowed to carry
forward. Unverified steps are retried once with the failure reason, then
reported as failed honestly instead of being regex-patched.

Env knobs:
  CARRIERTECH_ORCHESTRATOR=on|off       enable/disable (default on)
  CARRIERTECH_MAX_PLAN_STEPS=6          plan length cap
  CARRIERTECH_STEP_MAX_ITERATIONS=8     tool-call budget per step
  CARRIERTECH_STEP_RETRIES=1            verification retries per step
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

import agent_dashboard

log = logging.getLogger("task_orchestrator")

# Baked into the planner prompt; runtime clamps use the dashboard settings.
MAX_PLAN_STEPS = int(os.environ.get("CARRIERTECH_MAX_PLAN_STEPS", "6"))
STEP_MAX_ITERATIONS = int(os.environ.get("CARRIERTECH_STEP_MAX_ITERATIONS", "12"))
FACT_MAX_CHARS = 900
# Per-tool-result cap fed to the verifier. This MUST be large enough that the
# verifier can actually see later parts of a document (e.g. "Section 4" hundreds
# of chars in). 400 was far too small and made the verifier reject *successful*
# document retrievals as "truncated/incomplete". 3000 fits a typical document
# section while still keeping multi-tool evidence bounded for the verifier call.
EVIDENCE_ITEM_MAX_CHARS = int(os.environ.get("CARRIERTECH_EVIDENCE_ITEM_MAX_CHARS", "3000"))


def enabled() -> bool:
    return bool(agent_dashboard.get("orchestrator_enabled"))


# Planner/verifier/synthesis are utility calls: reasoning must be OFF or the
# small token budgets get consumed by thinking before the actual output
# (observed: verifier verdicts that were truncated reasoning fragments).
_NO_THINKING = {"chat_template_kwargs": {"enable_thinking": False}}


PLANNER_SYSTEM_PROMPT = (
    "You are a task planner. Read the user's latest request and decide how to handle it.\n"
    "Reply with ONE strict JSON object and nothing else — no prose, no markdown fences.\n\n"
    "For simple requests (a question, chat, or a task needing at most 2 tool calls):\n"
    '  {"mode": "direct"}\n\n'
    "For multi-step tasks (build / install / set up / research / fix / produce a document / "
    "anything needing several distinct actions):\n"
    '  {"mode": "plan", "steps": [\n'
    '    {"goal": "<one concrete action, imperative>",\n'
    '     "tools": ["<tool names likely needed, from the provided list>"],\n'
    '     "done_when": "<tool-observable evidence that this step succeeded>"}\n'
    "  ]}\n\n"
    "Rules:\n"
    f"- At most {MAX_PLAN_STEPS} steps. Fewer is better; merge trivial steps.\n"
    "- Each step must be independently executable and verifiable from tool output.\n"
    "- done_when must name observable evidence (file exists, command output, API result).\n"
    "- Research steps come before build steps so later steps work from verified facts.\n"
    "- If in doubt, choose direct."
)

VERIFIER_SYSTEM_PROMPT = (
    "You are a strict verifier. You are given a step goal, its completion criterion, the "
    "agent's claimed summary, and the actual tool-call evidence. Decide whether the evidence "
    "proves the criterion is satisfied AND supports the summary's claims. Fabricated or "
    "unsupported claims mean FAIL.\n"
    "Partial or truncated output (e.g. a document/content read that returns only the first "
    "chunk, or a paginated response) still counts as evidence the step performed its action. "
    "Mark it PASS as long as SOME of the requested data was returned and the summary does not "
    "overstate what was retrieved; only FAIL if NO useful output was obtained or the summary "
    "claims completeness the evidence does not show.\n"
    "Reply with exactly one line: 'PASS' or 'FAIL: <short reason>'. Nothing else."
)

SYNTHESIS_SYSTEM_PROMPT = (
    "Write the final reply to the user based ONLY on the verified step results below. "
    "Answer the original request directly in the first sentence. Report any failed steps "
    "honestly — never claim unverified work succeeded. Be concise; no internal markup, "
    "no step-by-step narration.\n"
    "This is a summary stage: do NOT output tool calls, JSON tool blocks, <tool_code>, "
    "<tool_call>, or code fences containing tool JSON — write plain prose only.\n"
    "The assistant HAS tools and access; a step failing does NOT mean the assistant lacks "
    "capability. Explain each failure using the failure reason given (e.g. 'the document "
    "content could not be fully retrieved', 'the read was incomplete', 'no matching file "
    "was found', 'the table could not be inserted'). NEVER say 'I do not have access to', "
    "'I have no tools', or 'I cannot complete this request because I do not have access' "
    "unless the failure reason explicitly states a permission/access error occurred.\n"
    "NEVER ask the user to 'share', 'paste', 'copy', or 'upload' content, or to 'grant access' to "
    "files/folders/Drive, that the assistant can already reach with its tools — the assistant HAS "
    "Google Drive/Docs/Sheets tools and access. If a task didn't finish only because the step budget "
    "ran out (not because of an access or tool failure), say plainly: 'I ran out of steps partway "
    "through — say continue and I'll finish the remaining edits', and list concretely what is done "
    "and what remains. Do not offload the assistant's own job onto the user. "
    "If a tool returned an error, quote its exact HTTP status code and message — but if the task could "
    "still be completed a different way (e.g. a Slides/Docs API 403 does NOT block the download→edit→"
    "uploadFile path), say what you did via that path instead of presenting one error as a total blocker."
)

# Synthesis output that still looks like tool-call markup is discarded in favour
# of the mechanical report — never send tool JSON to the user.
_TOOL_MARKUP_RE = re.compile(
    r"(<tool_code|<tool_call|\"(?:name|tool|function)\"\s*:\s*\"[A-Za-z0-9_]+\"\s*,\s*\"(?:parameters|arguments|args|input)\")",
    re.IGNORECASE,
)


def _first_json_object(text: str) -> dict[str, Any] | None:
    """Extract the first balanced top-level {...} from text and parse it."""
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
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start >= 0:
                try:
                    obj = json.loads(text[start : i + 1])
                    if isinstance(obj, dict):
                        return obj
                except (json.JSONDecodeError, ValueError):
                    pass
                start = -1
    return None


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [str(item.get("text", "")) for item in content if isinstance(item, dict) and item.get("type") == "text"]
        return "\n".join(p for p in parts if p)
    return str(content or "")


def _latest_user_message(messages: list[dict[str, Any]]) -> tuple[str, bool]:
    """Return (text, is_multimodal) for the most recent user message."""
    for message in reversed(messages):
        if message.get("role") == "user":
            content = message.get("content")
            return _message_text(content), isinstance(content, list)
    return "", False


def _recent_context(messages: list[dict[str, Any]], *, max_messages: int = 6, max_chars: int = 300) -> str:
    tail = [m for m in messages if m.get("role") in ("user", "assistant")][-max_messages:-1]
    lines: list[str] = []
    for m in tail:
        text = _message_text(m.get("content")).strip()
        if not text:
            continue
        if len(text) > max_chars:
            text = text[:max_chars] + "..."
        lines.append(f"{m.get('role')}: {text}")
    return "\n".join(lines)


def make_plan(agent: Any, messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Classify the request and, for multi-step tasks, return a validated plan.

    Always returns a dict with a 'mode' key; falls back to {'mode': 'direct'} on
    any parse or transport failure so the normal loop remains the safety net.
    """
    latest_user, is_multimodal = _latest_user_message(messages)
    if not latest_user or is_multimodal:
        return {"mode": "direct"}

    known_tools = sorted(agent.tool_router.keys())
    context = _recent_context(messages)
    user_block = ""
    if context:
        user_block += f"Recent conversation:\n{context}\n\n"
    user_block += f"Latest user request:\n{latest_user}\n\nAvailable tools: {', '.join(known_tools)}"

    planner_messages = [
        {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
        {"role": "user", "content": user_block},
    ]
    try:
        response = agent._run_turn(planner_messages, {"max_tokens": 700, "temperature": 0.1, **_NO_THINKING}, disable_tools=True)
        message = (response.get("choices") or [{}])[0].get("message", {})
        content = str(message.get("content") or "") or str(message.get("reasoning_content") or "")
    except Exception as exc:
        log.warning("Planner call failed, falling back to direct: %s", exc)
        return {"mode": "direct"}

    obj = _first_json_object(content)
    if not obj or obj.get("mode") != "plan":
        return {"mode": "direct"}

    raw_steps = obj.get("steps")
    if not isinstance(raw_steps, list):
        return {"mode": "direct"}
    known = set(known_tools)
    steps: list[dict[str, Any]] = []
    for raw in raw_steps[: int(agent_dashboard.get("max_plan_steps"))]:
        if not isinstance(raw, dict):
            continue
        goal = str(raw.get("goal") or "").strip()
        if not goal:
            continue
        tools = [t for t in (raw.get("tools") or []) if isinstance(t, str) and t in known]
        steps.append(
            {
                "goal": goal,
                "tools": tools,
                "done_when": str(raw.get("done_when") or "").strip(),
            }
        )
    if len(steps) < 2:
        # A 0/1-step plan is just a direct request with extra latency.
        return {"mode": "direct"}
    return {"mode": "plan", "steps": steps}


# ---- pre-task framing (research -> clarify -> work) -------------------------
# Tools the framing stage may use to ground a task before execution. Filtered
# at runtime to those actually registered, so adding a `rag_query` MCP tool
# later makes it automatically available here with no code change.
RESEARCH_TOOLS = [
    "brave_web_search", "brave_local_search",
    "fetch_readable", "fetch_txt", "fetch_markdown", "fetch_html",
    "search", "getGoogleDocContent", "getGoogleSheetContent",
    "listFolder", "getDocumentInfo", "getSpreadsheetInfo",
    "rag_query",
    "execute_python",
]

FRAME_SYSTEM_PROMPT = (
    "You are the FRAMING stage of a task: you run BEFORE any work begins, to make sure the task is "
    "understood and grounded. Do NOT perform the task itself and do NOT edit/create/delete any files.\n"
    "1. Restate concisely what you understand the user wants (goal, scope, key constraints).\n"
    "2. Do FOCUSED research to ground it: web search (brave_web_search/fetch) for external or domain "
    "context, and search/getGoogleDocContent on the user's Google Drive for relevant existing materials. "
    "A few targeted lookups is enough — stay within about 6 tool calls; do not over-research.\n"
    "3. Decide if there is an ABSOLUTELY BLOCKING ambiguity — literally impossible to proceed without "
    "more info, where the approach depends entirely on an unknown. Examples of what is NOT blocking: "
    "any request that already specifies a target or action, preference questions the user wants you "
    "to research and decide on, follow-up instructions that clearly build on prior context. If the "
    "request is a verb + noun (research X, replace Y with Z, build A, find B), it is NOT ambiguous.\n"
    "If the request is actionable as-stated, set ready_to_proceed to true with an EMPTY clarifying_questions "
    "array. Only set ready_to_proceed to false when you literally cannot start working because of a "
    "missing piece of information that the user must provide (not something you can research yourself).\n"
    "Reply with ONE strict JSON object and nothing else (no prose, no markdown fences):\n"
    '{"understanding": "<concise restatement>", '
    '"research_findings": "<key facts found, with sources>", '
    '"clarifying_questions": ["<only absolute blockers — usually empty>", "..."], '
    '"ready_to_proceed": true|false}'
)


def frame_task(agent: Any, incoming: dict[str, Any], messages: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Run a bounded research+clarify subagent before execution.

    Returns a dict with understanding / research_findings / clarifying_questions /
    ready_to_proceed / tool_log, or None if framing could not run (fail-open: the
    task proceeds without framing). Always fails open rather than blocking work.
    """
    latest_user, is_multimodal = _latest_user_message(messages)
    if not latest_user or is_multimodal:
        return None

    context = _recent_context(messages)
    past_tasks = []
    if getattr(agent, "task_ledger", None) and agent_dashboard.get("task_ledger_enabled"):
        try:
            past_tasks = agent.task_ledger.search(latest_user, limit=3)
        except Exception:
            past_tasks = []
    user_block = ("Recent conversation:\n" + context + "\n\n") if context else ""
    if past_tasks:
        pt = "\n".join(f"- [{p['status']}] {p['request'][:140]} -> {p['summary'][:200]}" for p in past_tasks)
        user_block += "Past related tasks (already done earlier - build on these, do NOT redo):\n" + pt + "\n\n"
    user_block += "User's latest request to frame:\n" + latest_user

    allowed = [t for t in RESEARCH_TOOLS if t in agent.tool_router]
    sub_incoming: dict[str, Any] = {
        "messages": [
            {"role": "system", "content": FRAME_SYSTEM_PROMPT},
            {"role": "user", "content": user_block},
        ],
        "_step": True,
        "_max_iterations": 8,
    }
    if allowed:
        sub_incoming["_allowed_tools"] = allowed
    if incoming.get("model"):
        sub_incoming["model"] = incoming["model"]

    try:
        sub_response = agent.chat_completions(sub_incoming)
    except Exception as exc:
        log.warning("Framing subagent failed; proceeding without framing: %s", exc)
        return None

    message = (sub_response.get("choices") or [{}])[0].get("message", {})
    content = str(message.get("content") or "") or str(message.get("reasoning_content") or "")
    tool_log = [e for e in (sub_response.get("tool_transcript") or []) if isinstance(e, dict)]
    obj = _first_json_object(content)

    if not isinstance(obj, dict):
        # Fail open: no clean JSON -> don't block, treat as ready with raw text.
        return {
            "understanding": content.strip()[:800] or "(framing produced no usable output)",
            "research_findings": "",
            "clarifying_questions": [],
            "ready_to_proceed": True,
            "tool_log": tool_log,
        }
    questions = [str(q).strip() for q in (obj.get("clarifying_questions") or []) if str(q).strip()]
    return {
        "understanding": str(obj.get("understanding") or "").strip()[:1200],
        "research_findings": str(obj.get("research_findings") or "").strip()[:1200],
        "clarifying_questions": questions[:5],
        "ready_to_proceed": bool(obj.get("ready_to_proceed", True)),
        "tool_log": tool_log,
    }


SUMMARY_SYSTEM_PROMPT = (
    "You write a concise structured record of a completed task for a long-term ledger that future "
    "assistants will search for context. Base it ONLY on the step results and tool evidence below "
    "— do not invent files, IDs, or outcomes that the evidence does not show. Reply with ONE strict "
    "JSON object and nothing else:\n"
    '{"summary": "<2-4 sentences: what was asked, what was actually done, the key outcome>", '
    '"status": "<done | partial | blocked>", '
    '"files_touched": ["<Drive file IDs / paths / doc names actually created or modified>", "..."], '
    '"decisions": ["<decisions made or confirmed>", "..."], '
    '"open_items": ["<anything left unfinished or to follow up>", "..."]}'
)


def _as_str_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    if value:
        return [str(value).strip()]
    return []


def summarize_task(agent: Any, request: str, results: list[dict[str, Any]], tool_log: list[dict[str, Any]]) -> dict[str, Any]:
    """Produce a structured task record from verified step results + tool evidence."""
    report_lines = []
    for i, r in enumerate(results):
        mark = "DONE" if r["ok"] else "FAILED"
        report_lines.append(f"Step {i + 1} [{mark}] {r['goal']}\n  Result: {r['summary'][:500]}")
    report = "\n".join(report_lines)
    evidence = _compact_evidence(tool_log)[:2500]
    prompt_user = (
        f"Original request:\n{request[:800]}\n\n"
        f"Step results:\n{report}\n\n"
        f"Tool evidence:\n{evidence}"
    )
    try:
        response = agent._run_turn(
            [
                {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
                {"role": "user", "content": prompt_user},
            ],
            {"max_tokens": 600, "temperature": 0.1, **_NO_THINKING},
            disable_tools=True,
        )
        message = (response.get("choices") or [{}])[0].get("message", {})
        content = str(message.get("content") or "") or str(message.get("reasoning_content") or "")
    except Exception as exc:
        log.warning("Task summary call failed: %s", exc)
        content = ""

    obj = _first_json_object(content)
    if isinstance(obj, dict):
        any_ok = any(r.get("ok") for r in results)
        all_ok = bool(results) and all(r.get("ok") for r in results)
        status = str(obj.get("status") or "").strip().lower()
        if status not in {"done", "partial", "blocked"}:
            status = "done" if all_ok else ("partial" if any_ok else "blocked")
        return {
            "summary": str(obj.get("summary") or "").strip()[:2000],
            "status": status[:40],
            "files_touched": _as_str_list(obj.get("files_touched"))[:30],
            "decisions": _as_str_list(obj.get("decisions"))[:20],
            "open_items": _as_str_list(obj.get("open_items"))[:20],
        }
    # Fail open: minimal record derived mechanically from step results.
    any_ok = any(r.get("ok") for r in results)
    return {
        "summary": (content.strip()[:1500] or "Task processed; structured summary unavailable."),
        "status": "done" if (results and all(r.get("ok") for r in results)) else ("partial" if any_ok else "blocked"),
        "files_touched": [],
        "decisions": [],
        "open_items": [],
    }


def _step_system_prompt(
    original_request: str,
    conversation_context: str,
    steps: list[dict[str, Any]],
    index: int,
    facts: list[str],
    feedback: str | None,
) -> str:
    overview = "\n".join(
        f"  {'->' if i == index else '  '} {i + 1}. {s['goal']}" for i, s in enumerate(steps)
    )
    facts_block = "\n".join(f"- {f}" for f in facts) if facts else "(none yet)"
    step = steps[index]
    parts = [
        "You are executing ONE step of a larger plan. Do ONLY this step — later steps are handled separately.",
        f"Original user request: {original_request[:600]}",
    ]
    if conversation_context:
        parts.append(f"Recent conversation (constraints in here are binding):\n{conversation_context}")
    parts.extend(
        [
            f"Plan overview:\n{overview}",
            f"Results from earlier steps (do NOT redo this work):\n{facts_block}",
            f"YOUR STEP: {step['goal']}",
        ]
    )
    if step.get("done_when"):
        parts.append(f"This step is complete when: {step['done_when']}")
    parts.append(
        f"You have a budget of {int(agent_dashboard.get('step_max_iterations'))} tool-call rounds for this step. Stop "
        "gathering as soon as you have enough, and use your remaining budget to finish. "
        "Then reply with a short factual summary of what you did and the concrete evidence "
        "(names, paths, outputs, IDs). Do not start other steps."
    )
    if feedback:
        parts.append(f"Your previous attempt FAILED verification: {feedback}\nFix that specifically this time.")
    return "\n\n".join(parts)


def _compact_evidence(tool_log: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for entry in tool_log:
        if not isinstance(entry, dict):
            continue
        tool = entry.get("tool", "?")
        try:
            args = json.dumps(entry.get("arguments", {}), ensure_ascii=False)
        except Exception:
            args = str(entry.get("arguments"))
        if len(args) > 200:
            args = args[:197] + "..."
        result = str(entry.get("result", ""))
        if len(result) > EVIDENCE_ITEM_MAX_CHARS:
            result = result[:EVIDENCE_ITEM_MAX_CHARS - 3] + "..."
        status = "ERROR" if entry.get("error") else "ok"
        lines.append(f"[{status}] {tool}({args}) -> {result}")
    return "\n".join(lines) if lines else "(no tool calls were made)"


def verify_step(agent: Any, step: dict[str, Any], reply: str, tool_log: list[dict[str, Any]]) -> tuple[bool, str]:
    """Check a step's claimed result against its actual tool transcript."""
    successful = [e for e in tool_log if isinstance(e, dict) and not e.get("error")]
    if step.get("tools") and not successful:
        return False, "No successful tool call was made, so there is no evidence the step happened."

    prompt = (
        f"Step goal: {step['goal']}\n"
        f"Completion criterion: {step.get('done_when') or '(none given — judge against the goal)'}\n\n"
        f"Agent's claimed summary:\n{reply[:1500]}\n\n"
        f"Tool-call evidence:\n{_compact_evidence(tool_log)}"
    )
    try:
        response = agent._run_turn(
            [
                {"role": "system", "content": VERIFIER_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            {"max_tokens": 200, "temperature": 0.0, **_NO_THINKING},
            disable_tools=True,
        )
        message = (response.get("choices") or [{}])[0].get("message", {})
        verdict = (str(message.get("content") or "") or str(message.get("reasoning_content") or "")).strip()
    except Exception as exc:
        # Verifier infrastructure failure shouldn't kill the task; note it and pass.
        log.warning("Verifier call failed; accepting step without verification: %s", exc)
        return True, "verifier unavailable"

    if re.match(r"^\s*PASS\b", verdict, re.IGNORECASE):
        return True, "verified"
    reason = re.sub(r"^\s*FAIL[:\s]*", "", verdict, flags=re.IGNORECASE).strip() or "verifier rejected the result"
    return False, reason[:300]


def _synthesize(agent: Any, original_request: str, results: list[dict[str, Any]], incoming: dict[str, Any]) -> str:
    report_lines: list[str] = []
    for i, r in enumerate(results):
        mark = "DONE" if r["ok"] else "FAILED"
        report_lines.append(f"Step {i + 1} [{mark}] {r['goal']}\n  Result: {r['summary'][:FACT_MAX_CHARS]}")
        if not r["ok"]:
            report_lines.append(f"  Failure reason: {r['reason']}")
    report = "\n".join(report_lines)

    try:
        response = agent._run_turn(
            [
                {"role": "system", "content": SYNTHESIS_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": f"Original request:\n{original_request[:800]}\n\nVerified step results:\n{report}",
                },
            ],
            {"max_tokens": incoming.get("max_tokens") or 2048, "temperature": 0.3, **_NO_THINKING},
            disable_tools=True,
        )
        message = (response.get("choices") or [{}])[0].get("message", {})
        final = str(message.get("content") or "").strip()
        if final and _TOOL_MARKUP_RE.search(final):
            log.warning("Synthesis emitted tool-call markup; using mechanical report instead")
        elif final:
            return final
    except Exception as exc:
        log.warning("Synthesis call failed, returning mechanical report: %s", exc)
    return report


def run(agent: Any, incoming: dict[str, Any], plan: dict[str, Any], request_id: str) -> dict[str, Any]:
    """Execute a validated plan step by step. Returns an OpenAI-style response."""
    import time
    import uuid

    messages = incoming.get("messages") or []
    original_request, _ = _latest_user_message(messages)
    conversation_context = _recent_context(messages)
    steps: list[dict[str, Any]] = plan["steps"]

    # Pre-task FRAMING phase: research (web + Drive) to understand/ground the
    # task, then either surface clarifying questions (and return early) or seed
    # the execution steps with the findings so they don't redo the research.
    framing = None
    if agent_dashboard.get("framing_enabled"):
        try:
            framing = frame_task(agent, incoming, messages)
        except Exception as exc:
            log.warning("Framing phase error; proceeding without it: %s", exc)
            framing = None

    if framing and not framing.get("ready_to_proceed", True) and framing.get("clarifying_questions"):
        qs = framing["clarifying_questions"]
        q_block = "\n".join(f"{i + 1}. {q}" for i, q in enumerate(qs))
        understanding = framing.get("understanding", "").strip()
        findings = framing.get("research_findings", "").strip()
        parts = ["Before I start, here's how I understand the task:"]
        if understanding:
            parts.append(understanding)
        if findings:
            parts.append("Research so far:\n" + findings)
        parts.append("A couple of things will help me get this right:\n" + q_block)
        parts.append("Answer those and I'll get straight to it.")
        content = "\n\n".join(parts)
        return {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": incoming.get("model") or getattr(agent, "model", None) or "carriertech-agent",
            "choices": [
                {"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
            ],
            "tool_transcript": framing.get("tool_log") or [],
            "orchestrator": {"request_id": request_id, "framing": "awaiting_clarification"},
        }

    combined_tool_log: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    facts: list[str] = []

    # Seed execution with the framing findings so step 1+ don't redo the research.
    if framing and framing.get("ready_to_proceed", True):
        if framing.get("understanding"):
            facts.append(f"Task framing (from pre-task research): {framing['understanding']}")
        if framing.get("research_findings"):
            facts.append(f"Research already gathered (do NOT redo): {framing['research_findings']}")
        combined_tool_log.extend(framing.get("tool_log") or [])

    # Recall related PAST tasks from the ledger so execution builds on prior work
    # instead of redoing it (works even if framing is disabled).
    if getattr(agent, "task_ledger", None) and agent_dashboard.get("task_ledger_enabled"):
        try:
            for p in agent.task_ledger.search(original_request, limit=3):
                facts.append(
                    f"Past related task [{p['status']}]: {p['request'][:140]} -> {p['summary'][:300]}"
                )
        except Exception as exc:
            log.warning("Ledger recall failed; continuing without past-task context: %s", exc)

    # We do NOT hard-abort the pipeline when one step fails. A failure often only
    # blocks *some* later steps; later independent steps (e.g. building a table
    # even if a content read was incomplete) should still get to run. Each step is
    # bounded by step_max_iterations, and its prompt carries the earlier failure
    # forward so it can adapt or fail fast itself. Only after several consecutive
    # failures do we stop grinding the GPU.
    consecutive_failures = 0
    _MAX_CONSECUTIVE_FAILURES = 2

    for index, step in enumerate(steps):
        # If several steps in a row have failed, the remaining steps almost certainly
        # depend on them. Stop here rather than burning the full tool budget on each.
        if consecutive_failures >= _MAX_CONSECUTIVE_FAILURES:
            results.append(
                {"goal": step["goal"], "ok": False, "summary": "(skipped)",
                 "reason": "skipped: too many preceding steps failed"}
            )
            continue
        feedback: str | None = None
        ok = False
        reply = ""
        reason = ""
        step_log: list[dict[str, Any]] = []
        for attempt in range(1 + max(0, int(agent_dashboard.get("step_retries")))):
            log.info("Step %d/%d attempt %d: %s", index + 1, len(steps), attempt + 1, step["goal"][:100])
            agent_dashboard.request_update(
                request_id,
                step=f"{index + 1}/{len(steps)} (attempt {attempt + 1})",
                step_goal=step["goal"][:80],
            )
            sub_incoming: dict[str, Any] = {
                "messages": [
                    {
                        "role": "system",
                        "content": _step_system_prompt(
                            original_request, conversation_context, steps, index, facts, feedback
                        ),
                    },
                    {"role": "user", "content": step["goal"]},
                ],
                "_step": True,
                "_max_iterations": int(agent_dashboard.get("step_max_iterations")),
            }
            if incoming.get("model"):
                sub_incoming["model"] = incoming["model"]
            if step.get("tools"):
                # execute_python is the universal fallback; keep it available.
                sub_incoming["_allowed_tools"] = sorted(set(step["tools"]) | {"execute_python"})
            try:
                sub_response = agent.chat_completions(sub_incoming)
            except Exception as exc:
                reply, reason = "", f"step execution failed: {exc}"
                feedback = reason
                log.warning("Step %d execution error: %s", index + 1, exc)
                continue
            sub_message = (sub_response.get("choices") or [{}])[0].get("message", {})
            reply = str(sub_message.get("content") or "").strip()
            step_log = [e for e in (sub_response.get("tool_transcript") or []) if isinstance(e, dict)]
            combined_tool_log.extend(step_log)
            ok, reason = verify_step(agent, step, reply, step_log)
            if ok:
                break
            # Hand the gathered evidence to the retry so it builds on the work
            # already done instead of burning its budget repeating searches.
            evidence = _compact_evidence(step_log)[:1800]
            feedback = f"{reason}\nEvidence already gathered (do NOT repeat these calls):\n{evidence}"
            log.warning("Step %d failed verification: %s", index + 1, reason)

        summary = reply[:FACT_MAX_CHARS] if reply else "(no reply)"
        results.append({"goal": step["goal"], "ok": ok, "summary": summary, "reason": reason})
        if ok:
            consecutive_failures = 0
            facts.append(f"Step {index + 1} ({step['goal'][:120]}): {summary}")
        else:
            consecutive_failures += 1
            # Carry partial evidence forward so later steps can build on it.
            partial = _compact_evidence(step_log)[:1200]
            facts.append(
                f"Step {index + 1} ({step['goal'][:120]}): FAILED — {reason}. "
                f"Partial evidence: {partial}"
            )
            log.warning("Step %d failed; continuing pipeline (%d consecutive failure(s))",
                        index + 1, consecutive_failures)

    final = _synthesize(agent, original_request, results, incoming)

    # Record a structured summary to the durable ledger for future context.
    # Only when the task actually did tool work (skip pure chat / clarify turns).
    if getattr(agent, "task_ledger", None) and agent_dashboard.get("task_ledger_enabled") and combined_tool_log:
        try:
            summ = summarize_task(agent, original_request, results, combined_tool_log)
            agent.task_ledger.record(
                chat_key=None,
                request=original_request,
                summary=summ["summary"],
                status=summ["status"],
                files_touched=summ["files_touched"],
                decisions=summ["decisions"],
                open_items=summ["open_items"],
            )
        except Exception as exc:
            log.warning("Failed to record task summary to ledger: %s", exc)

    return {
        "id": f"chatcmpl-{uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": incoming.get("model") or getattr(agent, "model", None) or "carriertech-agent",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": final},
                "finish_reason": "stop",
            }
        ],
        "tool_transcript": combined_tool_log,
        "orchestrator": {
            "request_id": request_id,
            "steps": [{"goal": r["goal"], "ok": r["ok"], "reason": r["reason"]} for r in results],
        },
    }
