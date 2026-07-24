#!/usr/bin/env python3
"""Headless Google OAuth for the CarrierTech web client — no browser on this machine.

This is a web OAuth client (only https://sale-agents.com/auth/callback is a
registered redirect URI, no localhost), so InstalledAppFlow.run_local_server()
can't be used on a headless box. This script does a manual copy-paste flow.

Two modes (the flow uses PKCE, so state is cached between runs):

  1) Print the authorization URL (and cache PKCE state):
       ./.venv/bin/python auth_google_manual.py url

  2) Exchange a code and cache the token:
       ./.venv/bin/python auth_google_manual.py token "<code or full redirect URL>"

Steps:
  a) Run `url` -> open the printed link on ANY device (phone, laptop browser).
  b) Sign in and approve. Google redirects to
     https://sale-agents.com/auth/callback?code=...&scope=...
     That page may show an error/404 — that is EXPECTED.
  c) Copy the FULL URL from the address bar (or just the code=... value).
  d) Run `token "<what you copied>"`. Token is saved to .google-oauth-token.json
     (the file google_mcp.py reads).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from google_mcp import SCOPES  # noqa: F401  (kept for reference)

from google_auth_oauthlib.flow import Flow

# Scopes actually approved on this OAuth consent screen. The `drafts` scope in
# google_mcp.SCOPES is NOT registered here, so we request the valid subset only.
# (Read/search/list mail + calendar. Draft tools need `drafts` added in the
# Google Cloud Console to work.)
AUTH_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.events",
]

CREDS = sorted(ROOT.glob("client_secret_*.json"))
if not CREDS:
    print("No client_secret_*.json in repo root.", file=sys.stderr)
    sys.exit(1)
CREDS_FILE = str(CREDS[0])
TOKEN_PATH = str(ROOT / ".google-oauth-token.json")
STATE_PATH = str(ROOT / ".google-oauth-flow-state.json")
REDIRECT_URI = "https://sale-agents.com/auth/callback"


def _make_flow() -> Flow:
    return Flow.from_client_secrets_file(CREDS_FILE, scopes=AUTH_SCOPES, redirect_uri=REDIRECT_URI)


def _print_url() -> None:
    flow = _make_flow()
    auth_url, state = flow.authorization_url(access_type="offline")
    # Persist PKCE verifier + state so the separate `token` run can complete the exchange.
    Path(STATE_PATH).write_text(
        json.dumps({"state": state, "code_verifier": flow.code_verifier})
    )
    print("=" * 72)
    print("Open this URL on any device with a browser (phone / another laptop):\n")
    print(auth_url)
    print("=" * 72)
    print("\nAfter approval you'll land on a URL like:")
    print("  https://sale-agents.com/auth/callback?code=4/0A...&scope=...")
    print("That page may error / 404 — that's fine. Copy the code and run:")
    print(f'  ./.venv/bin/python {Path(__file__).name} token "<paste-code-here>"')
    print(f"\n(PKCE state cached at {STATE_PATH} — keep it until exchange is done.)")


def _extract_code(arg: str) -> str:
    # Accept either a full redirect URL or a bare code.
    if arg.startswith("http"):
        qs = parse_qs(urlparse(arg).query)
        code = qs.get("code", [None])[0]
        if code:
            return code
    return arg.split("code=")[-1].split("&")[0].strip()


def _exchange(arg: str) -> None:
    code = _extract_code(arg)
    if not code:
        print("Could not find an authorization code in the input.", file=sys.stderr)
        sys.exit(1)
    state_path = Path(STATE_PATH)
    if not state_path.exists():
        print(
            f"Missing {STATE_PATH}. Run `url` mode first on this same machine, then "
            "exchange within a few minutes (codes expire).",
            file=sys.stderr,
        )
        sys.exit(1)
    saved = json.loads(state_path.read_text())
    flow = _make_flow()
    flow.code_verifier = saved.get("code_verifier")
    state = saved.get("state")
    try:
        flow.fetch_token(code=code, state=state)
    except Exception as exc:
        print(f"Token exchange failed: {exc}", file=sys.stderr)
        print("Codes expire quickly (~10 min) and can be used once. Re-run `url` to retry.", file=sys.stderr)
        sys.exit(1)
    creds = flow.credentials
    data = json.loads(creds.to_json())
    # Persist the scopes actually granted (do not force google_mcp's full set,
    # which includes an unapproved `drafts` scope).
    Path(TOKEN_PATH).write_text(json.dumps(data, indent=2))
    state_path.unlink(missing_ok=True)  # clean up PKCE state
    print(f"Auth successful. Token cached at {TOKEN_PATH}")
    print(f"refresh_token present: {bool(data.get('refresh_token'))}")


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in {"url", "token"}:
        print(__doc__)
        sys.exit(1)
    if sys.argv[1] == "url":
        _print_url()
    else:
        if len(sys.argv) < 3:
            print('Usage: auth_google_manual.py token "<code or redirect URL>"', file=sys.stderr)
            sys.exit(1)
        _exchange(sys.argv[2])


if __name__ == "__main__":
    main()
