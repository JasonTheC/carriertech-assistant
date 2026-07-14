#!/usr/bin/env python3
"""
Group raw transcript events into episodes and emit review candidates.

Input:  .carriertech-llm-transcript.jsonl (event stream, grouped by request_id)
Output: finetune/review_queue.jsonl (one candidate episode per line, unreviewed)

Each output record:
{
  "id": request_id,
  "ts": first event timestamp,
  "user_prompt": str,               # your original message (reference, not edited)
  "reasoning_trace": str,           # concatenated reasoning_content across turns (candidate to edit)
  "tool_calls": [...],              # tool name + args + result, trimmed (reference, not edited)
  "final_reply": str,               # candidate final answer text (candidate to edit)
  "status": "pending"
}
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

TRANSCRIPT = Path(__file__).resolve().parent.parent / ".carriertech-llm-transcript.jsonl"
OUT = Path(__file__).resolve().parent / "review_queue.jsonl"

MAX_TOOL_RESULT_CHARS = 800


def extract_user_prompt(request_event: dict) -> str:
    messages = request_event.get("messages", [])
    for msg in reversed(messages):
        if msg.get("role") == "user":
            return msg.get("content", "")
    return ""


def trim(s: str, n: int) -> str:
    if s is None:
        return ""
    return s if len(s) <= n else s[:n] + f"... [truncated, {len(s)} chars total]"


def build_episodes():
    episodes = defaultdict(lambda: {
        "request_event": None,
        "llm_responses": [],
        "tool_calls": [],
        "final_response": None,
    })

    with open(TRANSCRIPT) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            rid = e.get("request_id")
            if not rid:
                continue
            ep = episodes[rid]
            evt = e.get("event")
            if evt == "request":
                ep["request_event"] = e
            elif evt == "llm_response":
                ep["llm_responses"].append(e)
            elif evt == "tool_call":
                ep["tool_calls"].append(e)
            elif evt == "final_response":
                ep["final_response"] = e
            # "plan" events ignored for now — separate planning-style dataset later

    return episodes


def episode_to_record(rid: str, ep: dict) -> dict | None:
    req = ep["request_event"]
    if req is None:
        return None

    user_prompt = extract_user_prompt(req)
    if not user_prompt.strip():
        return None

    reasoning_parts = []
    for r in ep["llm_responses"]:
        rc = r.get("reasoning_content") or ""
        if rc.strip():
            reasoning_parts.append(rc.strip())
    reasoning_trace = "\n\n---\n\n".join(reasoning_parts)

    tool_calls = []
    for tc in ep["tool_calls"]:
        tool_calls.append({
            "tool": tc.get("tool"),
            "arguments": tc.get("arguments"),
            "result": trim(str(tc.get("result", "")), MAX_TOOL_RESULT_CHARS),
        })

    final = ep["final_response"]
    if final is not None:
        final_reply = final.get("content", "")
    elif ep["llm_responses"]:
        final_reply = ep["llm_responses"][-1].get("content", "")
    else:
        final_reply = ""

    if not final_reply.strip() and not tool_calls:
        return None

    return {
        "id": rid,
        "ts": req.get("ts"),
        "user_prompt": user_prompt,
        "reasoning_trace": reasoning_trace,
        "tool_calls": tool_calls,
        "final_reply": final_reply,
        "status": "pending",
        "edited_reasoning": None,
        "edited_reply": None,
    }


def main():
    if not TRANSCRIPT.exists():
        print(f"transcript not found: {TRANSCRIPT}", file=sys.stderr)
        sys.exit(1)

    episodes = build_episodes()
    records = []
    for rid, ep in episodes.items():
        rec = episode_to_record(rid, ep)
        if rec:
            records.append(rec)

    records.sort(key=lambda r: r["ts"] or "")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w") as f:
        for rec in records:
            f.write(json.dumps(rec) + "\n")

    print(f"wrote {len(records)} candidate episodes to {OUT}")
    print(f"skipped {len(episodes) - len(records)} empty/unusable episodes")


if __name__ == "__main__":
    main()
