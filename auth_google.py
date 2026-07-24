#!/usr/bin/env python3
"""One-time OAuth authorization. Opens browser for consent.

Auto-discovers the client_secret_*.json in the repo root and caches the token
at .google-oauth-token.json (matching google_mcp.py's default --token-path).
Run with the project venv:  ./.venv/bin/python auth_google.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from google_mcp import _load_credentials

_CREDS = sorted(ROOT.glob("client_secret_*.json"))
CREDS_FILE = str(_CREDS[0]) if _CREDS else None
TOKEN_PATH = str(ROOT / ".google-oauth-token.json")

if not CREDS_FILE:
    print("No client_secret_*.json found in repo root.", file=sys.stderr)
    sys.exit(1)

print("Opening browser for Google sign-in...")
print("(Make sure 'http://localhost' is an authorized redirect URI in Google Cloud Console)")
print(f"  credentials: {CREDS_FILE}")
print(f"  token cache: {TOKEN_PATH}\n")

try:
    creds = _load_credentials(CREDS_FILE, TOKEN_PATH)
    print(f"\nAuth successful! Token cached at {TOKEN_PATH}")
except Exception as e:
    print(f"\nFailed: {e}", file=sys.stderr)
    if "redirect_uri_mismatch" in str(e).lower() or "invalid_client" in str(e).lower():
        print("\nYou need to add 'http://localhost' as an authorized redirect URI:")
        print("  https://console.cloud.google.com/apis/credentials")
    sys.exit(1)
