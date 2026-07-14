#!/usr/bin/env python3
"""Microsoft Teams Integration MCP Server"""
import json, logging, os, time, subprocess, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("teams_mcp")
DEFAULT_PORT = 8914

TOOLS = [
    {
        "name": "teams_send_message",
        "description": "Send a message to a Microsoft Teams channel or chat.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel_id": {"type": "string", "description": "Teams channel ID"},
                "message": {"type": "string", "description": "Message text to send"},
                "thread_id": {"type": "string", "description": "Optional thread ID to reply to"}
            },
            "required": ["channel_id", "message"]
        }
    },
    {
        "name": "teams_list_channels",
        "description": "List Microsoft Teams channels in a team.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "team_id": {"type": "string", "description": "Teams team ID"}
            },
            "required": ["team_id"]
        }
    },
    {
        "name": "teams_search_messages",
        "description": "Search messages in Microsoft Teams.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "team_id": {"type": "string", "description": "Optional team ID to scope search"}
            },
            "required": ["query"]
        }
    }
]
class TeamsEngine:
    def __init__(self):
        self.client_id = os.environ.get("TEAMS_CLIENT_ID", "")
        self.client_secret = os.environ.get("TEAMS_CLIENT_SECRET", "")
        self.tenant_id = os.environ.get("TEAMS_TENANT_ID", "")
        self.token = None
        self.token_expiry = 0

    def get_token(self):
        import requests
        import time
        if self.token and time.time() < self.token_expiry:
            return self.token
        if not all([self.client_id, self.client_secret, self.tenant_id]):
            raise ValueError("Teams credentials not configured")
        r = requests.post(f"https://login.microsoftonline.com/{self.tenant_id}/oauth2/v2.0/token", data={
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "scope": "https://graph.microsoft.com/.default"
        })
        r.raise_for_status()
        data = r.json()
        self.token = data["access_token"]
        self.token_expiry = time.time() + data.get("expires_in", 3600) - 300
        return self.token

    def send_message(self, channel_id, message, thread_id=None):
        import requests
        token = self.get_token()
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        url = f"https://graph.microsoft.com/v1.0/teams/channels/{channel_id}/messages"
        body = {"body": {"content": message}}
        if thread_id:
            url += f"/{thread_id}/replies"
        r = requests.post(url, headers=headers, json=body)
        return {"status": r.status_code, "response": r.text}

    def list_channels(self, team_id):
        import requests
        token = self.get_token()
        headers = {"Authorization": f"Bearer {token}"}
        url = f"https://graph.microsoft.com/v1.0/teams/{team_id}/channels"
        r = requests.get(url, headers=headers)
        if r.status_code == 200:
            channels = []
            for ch in r.json().get("value", []):
                channels.append({"id": ch["id"], "name": ch["displayName"]})
            return {"channels": channels}
        return {"error": r.text}

    def search_messages(self, query, team_id=None):
        import requests
        token = self.get_token()
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        url = "https://graph.microsoft.com/v1.0/search/query"
        body = {
            "requests": [{
                "entityTypes": ["chatMessage"],
                "query": {"value": query, "type": "simple"},
                "top": 10
            }]
        }
        r = requests.post(url, headers=headers, json=body)
        if r.status_code == 200:
            data = r.json()
            results = []
            for hit in data.get("value", [{}])[0].get("hitsContainers", [{}])[0].get("hits", []):
                results.append(hit.get("resource", {}))
            return {"results": results}
        return {"error": r.text}
class MCPHandler(BaseHTTPRequestHandler):
    sessions = {}
    engine = TeamsEngine()

    def log_message(self, format, *args):
        pass

    def _json(self, data, session_id=None):
        body = json.dumps(data).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if session_id:
            self.send_header("mcp-session-id", session_id)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        try:
            if self.path != "/mcp":
                self.send_error(404)
                return
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            req = json.loads(body.decode("utf-8"))
        except Exception as e:
            try: self.send_error(400)
            except: pass
            return

        method = req.get("method")
        req_id = req.get("id")

        if method == "initialize":
            sid = str(time.time()).replace(".", "") + str(id(req))[:8]
            self.sessions[sid] = time.time()
            self._json({
                "jsonrpc": "2.0", "id": req_id,
                "result": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "teams-integration", "version": "1.0.0"}
                }
            }, session_id=sid)
            return
        sid = self.headers.get("mcp-session-id")
        if not sid or sid not in self.sessions:
            self._json({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Session required"}})
            return
        self.sessions[sid] = time.time()

        if method == "tools/list":
            self._json({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
            return

        if method == "tools/call":
            params = req.get("params") or {}
            name = params.get("name")
            args = params.get("arguments") or {}
            try:
                if name == "teams_send_message":
                    result = self.engine.send_message(args["channel_id"], args["message"], args.get("thread_id"))
                elif name == "teams_list_channels":
                    result = self.engine.list_channels(args["team_id"])
                elif name == "teams_search_messages":
                    result = self.engine.search_messages(args["query"], args.get("team_id"))
                else:
                    result = {"error": f"Unknown tool: {name}"}
                self._json({
                    "jsonrpc": "2.0", "id": req_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(result)}]}
                })
            except Exception as e:
                log.error(f"Tool error: {e}", exc_info=True)
                self._json({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": f"Error: {str(e)}"}], "isError": True}})
            return
        self._json({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})

def main():
    port = int(os.environ.get("PORT", DEFAULT_PORT))
    server = ThreadingHTTPServer(("0.0.0.0", port), MCPHandler)
    log.info(f"Teams MCP server starting on port {port}")
    print(f"Teams MCP server running on port {port}", flush=True)
    server.serve_forever()

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()