#!/usr/bin/env python3
"""MCP server for ZeroBounce email verification."""
import json
import urllib.request
import urllib.parse
import threading
import http.server
import sys

API_KEY = "794fc2be8cad4dc08be4b4a203b1b540"  # placeholder
VERIFY_URL = "https://api.zerobounce.net/v2/validate"
BALANCE_URL = "https://api.zerobounce.net/v2/getbalance"

class MCPHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path == "/mcp":
            content_length = int(self.headers["Content-Length"])
            body = json.loads(self.rfile.read(content_length))
            
            if body.get("method") == "initialize":
                self._respond({
                    "capabilities": {
                        "tools": {
                            "list": True
                        }
                    }
                })
            elif body.get("method") == "tools/list":
                self._respond({
                    "tools": [
                        {
                            "name": "zerobounce_verify",
                            "description": "Verify a single email address using ZeroBounce API",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "email": {"type": "string", "description": "Email address to verify"}
                                },
                                "required": ["email"]
                            }
                        },
                        {
                            "name": "zerobounce_batch_verify",
                            "description": "Verify multiple email addresses using ZeroBounce API",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "emails": {"type": "array", "items": {"type": "string"}, "description": "List of email addresses to verify"}
                                },
                                "required": ["emails"]
                            }
                        },
                        {
                            "name": "zerobounce_balance",
                            "description": "Check remaining ZeroBounce API credits",
                            "inputSchema": {
                                "type": "object",
                                "properties": {}
                            }
                        }
                    ]
                })
            elif body.get("method") == "tools/call":
                tool_name = body.get("params", {}).get("name")
                args = body.get("params", {}).get("arguments", {})
                
                if tool_name == "zerobounce_verify":
                    result = self._verify_email(args["email"])
                    self._respond({"content": [{"type": "text", "text": json.dumps(result, indent=2)}]})
                elif tool_name == "zerobounce_batch_verify":
                    results = []
                    for email in args["emails"]:
                        results.append(self._verify_email(email))
                    summary = {
                        "valid": sum(1 for r in results if r["status"] == "valid"),
                        "invalid": sum(1 for r in results if r["status"] == "invalid"),
                        "catch_all": sum(1 for r in results if r["status"] == "catch_all"),
                        "total": len(results),
                        "results": results
                    }
                    self._respond({"content": [{"type": "text", "text": json.dumps(summary, indent=2)}]})
                elif tool_name == "zerobounce_balance":
                    result = self._get_balance()
                    self._respond({"content": [{"type": "text", "text": json.dumps(result, indent=2)}]})
                else:
                    self._respond({"error": {"code": -32601, "message": f"Unknown tool: {tool_name}"}})
            else:
                self._respond({})
        else:
            self.send_response(404)
            self.end_headers()
    
    def _verify_email(self, email):
        if API_KEY == "your_api_key_here":
            return {"error": "API key not configured", "email": email}
        url = f"{VERIFY_URL}?api_key={API_KEY}&email={urllib.parse.quote(email)}"
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read())
        except Exception as e:
            return {"error": str(e), "email": email}
    
    def _get_balance(self):
        if API_KEY == "your_api_key_here":
            return {"error": "API key not configured"}
        url = f"{BALANCE_URL}?api_key={API_KEY}"
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read())
        except Exception as e:
            return {"error": str(e)}
    
    def _respond(self, data):
        resp = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        self.wfile.write(resp)
    
    def log_message(self, format, *args):
        pass  # suppress logs

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8910
    server = http.server.HTTPServer(("127.0.0.1", port), MCPHandler)
    print(f"ZeroBounce MCP server running on port {port}")
    server.serve_forever()
