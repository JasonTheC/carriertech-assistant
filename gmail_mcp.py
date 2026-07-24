#!/usr/bin/env python3
"""Gmail MCP server - download attachments, search and read Gmail messages"""

import json, os, sys, base64, urllib.request, urllib.error, urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime

TOKENS_PATH = os.environ.get("TOKENS_PATH", "/home/jason/.config/google-drive-mcp/tokens.json")

def get_access_token():
    with open(TOKENS_PATH) as f:
        token = json.load(f)
    return token["accounts"]["default"]["accessToken"]

def gmail_api(method, endpoint, headers=None, data=None):
    url = f"https://gmail.googleapis.com/gmail/v1/{endpoint}"
    if headers is None:
        headers = {}
    headers["Authorization"] = f"Bearer {get_access_token()}"
    if data:
        headers["Content-Type"] = "application/json"
        data = json.dumps(data).encode()
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        resp = urllib.request.urlopen(req)
        return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return {"error": f"HTTP {e.code}: {e.read().decode()[:300]}"}

def download_attachment(message_id, part_id, save_dir="/tmp/gmail_attachments"):
    """Download a specific attachment from a Gmail message"""
    res = gmail_api("GET", f"users/me/messages/{message_id}?format=full")
    if "error" in res:
        return {"error": res["error"]}
    
    payload = res.get("payload", {})
    
    def find_part(payload, target_part_id):
        if payload.get("partId") == target_part_id:
            return payload
        for part in payload.get("body", {}).get("parts", []):
            found = find_part(part, target_part_id)
            if found:
                return found
        return None
    
    part = find_part(payload, part_id)
    if not part:
        return {"error": f"Part {part_id} not found"}
    
    body = part.get("body", {})
    if not body.get("attachmentId"):
        return {"error": "Part has no attachment"}
    
    attachment_id = body["attachmentId"]
    filename = part.get("filename", f"attachment_{attachment_id[:8]}")
    
    # Download attachment
    att_res = gmail_api("GET", f"users/me/messages/{message_id}/attachments/{attachment_id}")
    if "error" in att_res:
        return {"error": att_res["error"]}
    
    data_bytes = base64.urlsafe_b64decode(att_res["data"])
    
    os.makedirs(save_dir, exist_ok=True)
    filepath = os.path.join(save_dir, filename)
    with open(filepath, "wb") as f:
        f.write(data_bytes)
    
    return {"filename": filename, "path": filepath, "size": len(data_bytes)}

def list_attachments(message_id):
    """List all attachments in a message"""
    res = gmail_api("GET", f"users/me/messages/{message_id}?format=full")
    if "error" in res:
        return {"error": res["error"]}
    
    attachments = []
    payload = res.get("payload", {})
    
    def extract_parts(part):
        body = part.get("body", {})
        if body.get("attachmentId") or (body.get("mimeType") and "application/" in body.get("mimeType", "") and part.get("filename")):
            attachments.append({
                "filename": part.get("filename", "unknown"),
                "mimeType": part.get("mimeType", "unknown"),
                "partId": part.get("partId", "unknown"),
                "size": part.get("body", {}).get("size", 0),
                "attachmentId": body.get("attachmentId")
            })
        for sub in body.get("parts", []):
            extract_parts(sub)
    
    extract_parts(payload)
    return attachments

def search_messages(query, max_results=10):
    """Search Gmail messages"""
    res = gmail_api("GET", f"users/me/messages?q={urllib.parse.quote(query)}&maxResults={max_results}")
    if "error" in res:
        return {"error": res["error"]}
    
    results = []
    for msg in res.get("messages", []):
        msg_res = gmail_api("GET", f"users/me/messages/{msg['id']}?format=metadata&metadataHeaders=From,To,Subject,Date")
        payload = msg_res.get("payload", {})
        headers = {}
        for h in payload.get("headers", []):
            headers[h["name"]] = h["value"]
        
        attachments = []
        def extract_parts(part):
            body = part.get("body", {})
            if body.get("attachmentId") or (part.get("filename") and body.get("mimeType") and "application/" in body.get("mimeType", "")):
                attachments.append({"filename": part.get("filename", "unknown"), "mimeType": part.get("mimeType")})
            for sub in body.get("parts", []):
                extract_parts(sub)
        extract_parts(payload)
        
        results.append({
            "id": msg["id"],
            "from": headers.get("From", ""),
            "to": headers.get("To", ""),
            "subject": headers.get("Subject", ""),
            "date": headers.get("Date", ""),
            "snippet": msg_res.get("snippet", ""),
            "has_attachments": bool(attachments),
            "attachments": attachments
        })
    
    return results

class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        content_length = int(self.headers["Content-Length"])
        body = json.loads(self.rfile.read(content_length))
        
        if self.path == "/mcp":
            result = self.handle_mcp(body)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())
    
    def handle_mcp(self, body):
        method = body.get("method", "")
        params = body.get("params", {})
        
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": body.get("id"),
                "result": {
                    "capabilities": {
                        "tools": {}
                    },
                    "serverInfo": {"name": "gmail-mcp", "version": "0.1.0"}
                }
            }
        
        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": body.get("id"),
                "result": {
                    "tools": [
                        {
                            "name": "gmail_search",
                            "description": "Search Gmail messages. Query examples: 'has:attachment', 'from:someone@example.com', 'subject:invoice'. Returns up to 10 results with attachment info.",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "query": {"type": "string", "description": "Gmail search query (e.g. 'has:attachment', 'from:x@y.com subject:invoice')"},
                                    "max_results": {"type": "integer", "description": "Max results to return (1-50, default 10)"}
                                },
                                "required": ["query"]
                            }
                        },
                        {
                            "name": "gmail_download_attachment",
                            "description": "Download an attachment from a Gmail message. Returns the local file path.",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "message_id": {"type": "string", "description": "Gmail message ID (from gmail_search)"},
                                    "part_id": {"type": "string", "description": "Part ID of the attachment (from gmail_list_attachments). If omitted, downloads the first attachment."},
                                    "save_dir": {"type": "string", "description": "Directory to save the file (default: /tmp/gmail_attachments)"}
                                },
                                "required": ["message_id"]
                            }
                        },
                        {
                            "name": "gmail_list_attachments",
                            "description": "List all attachments in a Gmail message.",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "message_id": {"type": "string", "description": "Gmail message ID"}
                                },
                                "required": ["message_id"]
                            }
                        },
                        {
                            "name": "gmail_read_message",
                            "description": "Read the full text content of a Gmail message.",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "message_id": {"type": "string", "description": "Gmail message ID"}
                                },
                                "required": ["message_id"]
                            }
                        }
                    ]
                }
            }
        
        if method == "tools/call":
            tool_name = params.get("name", "")
            tool_params = params.get("arguments", {})
            
            if tool_name == "gmail_search":
                query = tool_params.get("query", "")
                max_results = tool_params.get("max_results", 10)
                return {"jsonrpc": "2.0", "id": body.get("id"), "result": {"content": [{"type": "text", "text": json.dumps(search_messages(query, max_results), indent=2)}]}}
            
            elif tool_name == "gmail_download_attachment":
                msg_id = tool_params.get("message_id", "")
                part_id = tool_params.get("part_id")
                save_dir = tool_params.get("save_dir", "/tmp/gmail_attachments")
                
                if not part_id:
                    atts = list_attachments(msg_id)
                    if isinstance(atts, dict) and "error" in atts:
                        return {"jsonrpc": "2.0", "id": body.get("id"), "result": {"content": [{"type": "text", "text": json.dumps(atts)}]}}
                    if atts:
                        part_id = atts[0]["partId"]
                    else:
                        return {"jsonrpc": "2.0", "id": body.get("id"), "result": {"content": [{"type": "text", "text": "No attachments found"}]}}
                
                result = download_attachment(msg_id, part_id, save_dir)
                return {"jsonrpc": "2.0", "id": body.get("id"), "result": {"content": [{"type": "text", "text": json.dumps(result, indent=2)}]}}
            
            elif tool_name == "gmail_list_attachments":
                msg_id = tool_params.get("message_id", "")
                result = list_attachments(msg_id)
                return {"jsonrpc": "2.0", "id": body.get("id"), "result": {"content": [{"type": "text", "text": json.dumps(result, indent=2)}]}}
            
            elif tool_name == "gmail_read_message":
                msg_id = tool_params.get("message_id", "")
                res = gmail_api("GET", f"users/me/messages/{msg_id}?format=full")
                if "error" in res:
                    return {"jsonrpc": "2.0", "id": body.get("id"), "result": {"content": [{"type": "text", "text": json.dumps(res)}]}}
                
                headers = {}
                for h in res.get("payload", {}).get("headers", []):
                    headers[h["name"]] = h["value"]
                
                def decode_body(part):
                    body = part.get("body", {})
                    data = body.get("data", "")
                    if not data:
                        return ""
                    raw = base64.urlsafe_b64decode(data)
                    charset = "utf-8"
                    ct = part.get("mimeType", "")
                    if "charset=" in ct.lower():
                        charset = ct.split("charset=")[-1].strip().strip('"')
                    try:
                        return raw.decode(charset, errors="replace")
                    except:
                        return raw.decode("utf-8", errors="replace")
                
                def extract_text(part, indent=0):
                    mime = part.get("mimeType", "")
                    if mime == "text/plain" or mime == "text/html":
                        return decode_body(part)
                    texts = []
                    for sub in part.get("body", {}).get("parts", []):
                        texts.append(extract_text(sub, indent + 1))
                    return "\n".join(t for t in texts if t)
                
                text = extract_text(res.get("payload", {}))
                return {"jsonrpc": "2.0", "id": body.get("id"), "result": {"content": [{"type": "text", "text": f"From: {headers.get('From', '')}\nTo: {headers.get('To', '')}\nSubject: {headers.get('Subject', '')}\nDate: {headers.get('Date', '')}\n\n--- Body ---\n{text[:5000]}"}]}}
            
            return {"jsonrpc": "2.0", "id": body.get("id"), "result": {"content": [{"type": "text", "text": f"Unknown tool: {tool_name}"}]}}
        
        return {"jsonrpc": "2.0", "id": body.get("id"), "result": {"content": [{"type": "text", "text": "Unknown method"}]}}
    
    def log_message(self, format, *args):
        pass

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8911
    server = HTTPServer(("127.0.0.1", port), Handler)
    print(f"Gmail MCP server running on port {port}")
    server.serve_forever()
