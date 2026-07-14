#!/usr/bin/env python3
"""One-time OAuth authorization. Opens browser for consent."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from google_mcp import _load_credentials, SCOPES

CREDS_FILE = "/home/server/Desktop/Agent/client_secret_2_704542069016-nul3i50dmaj544khcooqf07rungmmq02.apps.googleusercontent.com.json"
TOKEN_PATH = Path("/home/server/Desktop/Agent/.google-oauth-token.json")

print("Opening browser for Google sign-in...")
print("(Make sure 'http://localhost' is added as an authorized redirect URI\n in your Google Cloud Console OAuth settings)\n")

try:
    creds = _load_credentials(CREDS_FILE, str(TOKEN_PATH))
    print(f"\nAuth successful! Token cached at {TOKEN_PATH}")
except Exception as e:
    print(f"\nFailed: {e}", file=sys.stderr)
    if "redirect_uri_mismatch" in str(e).lower() or "invalid_client" in str(e).lower():
        print("\nYou need to add 'http://localhost' as an authorized redirect URI:")
        print("  https://console.cloud.google.com/apis/credentials?project=sale-agents-490107")
    sys.exit(1)
