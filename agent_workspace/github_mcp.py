#!/usr/bin/env python3
"""GitHub/GitLab MCP Server"""
import json, logging, os, time, subprocess, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("github_mcp")
DEFAULT_PORT = 8913

TOOLS = [
    {
        "name": "github_read_file",
        "description": "Read a file from a GitHub repository.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Repo in owner/repo format"},
                "path": {"type": "string", "description": "File path in repo"},
                "branch": {"type": "string", "default": "main", "description": "Branch name"}
            },
            "required": ["repo", "path"]
        }
    },
    {
        "name": "github_list_repo",
        "description": "List files/directories in a GitHub repository.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Repo in owner/repo format"},
                "path": {"type": "string", "default": "", "description": "Directory path"},
                "branch": {"type": "string", "default": "main", "description": "Branch name"}
            },
            "required": ["repo"]
        }
    },
    {
        "name": "github_search_code",
        "description": "Search GitHub code repositories.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "repo": {"type": "string", "description": "Optional repo filter"}
            },
            "required": ["query"]
        }
    }
]
class GitHubEngine:
    def __init__(self):
        self.token = os.environ.get("GITHUB_TOKEN", "")
        self.base_url = "https://api.github.com"

    def _headers(self):
        h = {"Accept": "application/vnd.github.v3+json"}
        if self.token:
            h["Authorization"] = f"token {self.token}"
        return h

    def read_file(self, repo, path, branch="main"):
        import requests
        url = f"{self.base_url}/repos/{repo}/contents/{path}"
        params = {"ref": branch}
        r = requests.get(url, headers=self._headers(), params=params)
        if r.status_code == 200:
            data = r.json()
            import base64
            content = base64.b64decode(data["content"]).decode("utf-8")
            return {"content": content[:10000], "path": path, "sha": data.get("sha", "")}
        return {"error": r.text}

    def list_repo(self, repo, path="", branch="main"):
        import requests
        url = f"{self.base_url}/repos/{repo}/contents/{path}"
        params = {"ref": branch}
        r = requests.get(url, headers=self._headers(), params=params)
        if r.status_code == 200:
            items = []
            for item in r.json():
                items.append({"name": item["name"], "type": item["type"], "path": item["path"]})
            return {"items": items}
        return {"error": r.text}

    def search_code(self, query, repo=None):
        import requests
        q = query
        if repo:
            q += f" repo:{repo}"
        url = f"{self.base_url}/search/code"
        params = {"q": q, "per_page": 10}
        r = requests.get(url, headers=self._headers(), params=params)
        if r.status_code == 200:
            data = r.json()
            results = []
            for item in data.get("items", [])[:10]:
                results.append({
                    "name": item["name"],
                    "path": item["path"],
                    "repo": item["repository"]["full_name"],
                    "url": item["html_url"]
                })
            return {"results": results}
        return {"error": r.text}
class MCPHandler(BaseHTTPRequestHandler):
    sessions = {}
    engine = GitHubEngine()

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
                    "serverInfo": {"name": "github-reader", "version": "1.0.0"}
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
                if name == "github_read_file":
                    result = self.engine.read_file(args["repo"], args["path"], args.get("branch", "main"))
                elif name == "github_list_repo":
                    result = self.engine.list_repo(args["repo"], args.get("path", ""), args.get("branch", "main"))
                elif name == "github_search_code":
                    result = self.engine.search_code(args["query"], args.get("repo"))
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
    log.info(f"GitHub MCP server starting on port {port}")
    print(f"GitHub MCP server running on port {port}", flush=True)
    server.serve_forever()

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()