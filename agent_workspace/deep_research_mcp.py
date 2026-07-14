#!/usr/bin/env python3
"""Deep Web Research MCP Server - General purpose deep research tool"""

import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urljoin
from typing import Any, Dict, List

log = logging.getLogger("deep_research_mcp")

DEFAULT_PORT = 8910

TOOLS = [
    {
        "name": "deep_research",
        "description": (
            "Perform deep web research on any topic. Searches multiple sources, "
            "extracts and analyzes content from discovered pages, and compiles structured findings. "
            "Use this for company research, contact discovery, market intelligence, "
            "competitor analysis, or any topic requiring thorough web investigation. "
            "Returns key findings, companies found, contacts found, and source URLs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Research query (e.g., 'community ultrasound providers England')"},
                "focus": {"type": "string", "enum": ["general", "companies", "contacts", "news"], "default": "general", "description": "Focus area"},
                "max_pages": {"type": "integer", "default": 10, "description": "Max pages to analyze (1-20)"}
            },
            "required": ["query"]
        }
    },
    {
        "name": "extract_page",
        "description": "Extract readable content from a specific URL, including title, main text, and links.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "URL to extract content from"}
            },
            "required": ["url"]
        }
    },
    {
        "name": "find_contacts",
        "description": "Find email addresses and key people related to a query. Searches web for contacts at companies or in roles.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What contacts to find (e.g., 'CEO healthcare companies UK')"},
                "max_results": {"type": "integer", "default": 20, "description": "Max contacts to return"}
            },
            "required": ["query"]
        }
    }
]


class ResearchEngine:
    def __init__(self):
        self.visited = set()
    
    def brave_search(self, query, count=10):
        """Search using Brave Search API"""
        import requests
        api_key = os.environ.get("BRAVE_API_KEY", "")
        if not api_key:
            return []
        try:
            r = requests.get(
                "https://api.search.brave.com/res/v1/web/search",
                headers={"Accept": "application/json", "X-Subscription-Token": api_key},
                params={"q": query, "count": count},
                timeout=15
            )
            if r.status_code == 200:
                data = r.json()
                results = []
                for item in data.get("web", {}).get("results", []):
                    results.append({
                        "title": item.get("title", ""),
                        "url": item.get("url", ""),
                        "snippet": item.get("description", "")
                    })
                return results
        except Exception as e:
            log.error(f"Brave search error: {e}")
        return []
    
    def fetch_content(self, url):
        """Fetch and extract readable content from a URL"""
        if url in self.visited:
            return None
        self.visited.add(url)
        
        import requests
        try:
            headers = {"User-Agent": "Mozilla/5.0 (compatible; DeepResearchBot/1.0)"}
            r = requests.get(url, headers=headers, timeout=20)
            r.raise_for_status()
            
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(r.content, "html.parser")
            
            # Remove scripts/styles
            for tag in soup(["script", "style", "nav", "footer", "header"]):
                tag.decompose()
            
            title = soup.title.string.strip() if soup.title else ""
            text = soup.get_text(separator="\n", strip=True)
            
            # Extract links
            links = []
            seen_links = set()
            for a in soup.find_all("a", href=True):
                href = a["href"]
                if href.startswith(("http://", "https://")):
                    if href not in seen_links and len(seen_links) < 30:
                        seen_links.add(href)
                        links.append(href)
                elif href.startswith("/") and len(links) < 30:
                    full_url = urljoin(url, href)
                    if full_url not in seen_links:
                        seen_links.add(full_url)
                        links.append(full_url)
            
            return {
                "title": title,
                "content": text[:8000],
                "links": links,
                "url": url
            }
        except Exception as e:
            log.error(f"Fetch error for {url}: {e}")
            return None
    
    def extract_emails(self, text):
        """Extract email addresses from text"""
        return re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", text)
    
    def extract_companies(self, text):
        """Extract potential company names"""
        patterns = [
            r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\s+(?:Ltd|Group|Healthcare|Health|Services|Solutions|Partners|Inc\.?|LLC))\b",
            r"\b([A-Z]{2,}(?:\s+[A-Z][a-z]+)*\s+(?:Ltd|Group|Healthcare|Health))\b"
        ]
        companies = set()
        for pattern in patterns:
            companies.update(re.findall(pattern, text))
        return list(companies)


def do_deep_research(query, focus="general", max_pages=10):
    """Main deep research function"""
    engine = ResearchEngine()
    
    # Build search queries based on focus
    if focus == "companies":
        queries = [query, f"{query} companies organizations", f"{query} businesses providers"]
    elif focus == "contacts":
        queries = [f"{query} contact email", f"{query} key people", f"{query} team directors"]
    elif focus == "news":
        queries = [f"{query} latest news", f"{query} recent updates"]
    else:
        queries = [query, f"{query} overview", f"{query} information"]
    
    all_results = []
    for q in queries:
        results = engine.brave_search(q, count=min(max_pages, 10))
        all_results.extend(results)
    
    # Deduplicate by URL
    seen_urls = set()
    unique_results = []
    for r in all_results:
        if r["url"] not in seen_urls:
            seen_urls.add(r["url"])
            unique_results.append(r)
    
    # Extract content from top results
    extracted = []
    all_emails = []
    all_companies = []
    
    for item in unique_results[:max_pages]:
        content = engine.fetch_content(item["url"])
        if content and content.get("content"):
            extracted.append(content)
            
            # Extract emails
            emails = engine.extract_emails(content["content"])
            all_emails.extend([e for e in emails if e not in all_emails])
            
            # Extract companies
            companies = engine.extract_companies(content["content"])
            all_companies.extend([c for c in companies if c not in all_companies])
    
    # Build report
    lines = [
        f"# Research Report: {query}",
        f"**Focus:** {focus} | **Pages analyzed:** {len(extracted)}",
        "",
        "---",
        "",
        "## Search Results",
    ]
    
    for i, r in enumerate(unique_results[:15]):
        lines.append(f"{i+1}. **{r['title']}** — {r['snippet'][:150]}")
        lines.append(f"   [{r['url']}]({r['url']})")
    
    if all_emails:
        lines.append("")
        lines.append("## Emails Found")
        for email in all_emails[:20]:
            lines.append(f"- {email}")
    
    if all_companies:
        lines.append("")
        lines.append("## Companies Mentioned")
        for company in all_companies[:20]:
            lines.append(f"- {company}")
    
    if extracted:
        lines.append("")
        lines.append("## Key Content Extracted")
        for i, content in enumerate(extracted[:5]):
            lines.append(f"### {content['title']}")
            # First 500 chars of content
            preview = content['content'][:500].replace('\n', ' ')
            lines.append(f"{preview}...")
            lines.append(f"[Full source]({content['url']})")
    
    lines.append("")
    lines.append("---")
    lines.append(f"**Sources:** {len(extracted)} pages | **Emails:** {len(all_emails)} | **Companies:** {len(all_companies)}")
    
    return "\n".join(lines)


def do_extract_page(url):
    """Extract content from a single page"""
    engine = ResearchEngine()
    content = engine.fetch_content(url)
    
    if not content:
        return f"Failed to extract content from {url}"
    
    lines = [
        f"# {content.get('title', 'No title')}",
        f"**URL:** {content.get('url')}",
        "",
        content.get('content', 'No content'),
        "",
        "---",
        f"**Links found:** {len(content.get('links', []))}"
    ]
    
    return "\n".join(lines)


def do_find_contacts(query, max_results=20):
    """Find contacts related to a query"""
    engine = ResearchEngine()
    
    # Search for contacts
    search_queries = [
        f"{query} contact email",
        f"{query} team members",
        f"{query} key people directors",
        f"{query} leadership"
    ]
    
    all_results = []
    for q in search_queries:
        results = engine.brave_search(q, count=10)
        all_results.extend(results)
    
    # Deduplicate
    seen_urls = set()
    unique = []
    for r in all_results:
        if r["url"] not in seen_urls:
            seen_urls.add(r["url"])
            unique.append(r)
    
    # Extract emails from pages
    all_emails = []
    email_sources = {}
    
    for item in unique[:max_results]:
        content = engine.fetch_content(item["url"])
        if content and content.get("content"):
            emails = engine.extract_emails(content["content"])
            for email in emails:
                if email not in all_emails:
                    all_emails.append(email)
                    email_sources[email] = content.get("url", "")
    
    # Build report
    lines = [
        f"# Contact Discovery: {query}",
        f"**Emails found:** {len(all_emails)}",
        "",
        "---",
        ""
    ]
    
    if all_emails:
        lines.append("| Email | Source |")
        lines.append("|-------|--------|")
        for email in all_emails[:max_results]:
            source = email_sources.get(email, "")
            short_source = source[:60]
            lines.append(f"| {email} | [{short_source}]({source}) |")
    else:
        lines.append("No email addresses found.")
    
    return "\n".join(lines)


class MCPHandler(BaseHTTPRequestHandler):
    sessions = {}
    
    def log_message(self, format, *args):
        log.debug(f"MCP: {format % args}")
    
    def _json(self, data, session_id=None):
        body = json.dumps(data).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if session_id:
            self.send_header("mcp-session-id", session_id)
        self.end_headers()
        self.wfile.write(body)
    
    def _rpc_error(self, http_code, code, message, req_id):
        self._json({
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": code, "message": message}
        })
    
    def do_POST(self):
        try:
            if self.path != "/mcp":
                self.send_error(404)
                return
            
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            req = json.loads(body.decode("utf-8"))
        except Exception as e:
            log.error(f"Parse error: {e}")
            try:
                self.send_error(400, "Parse error")
            except:
                pass
            return
        
        method = req.get("method")
        req_id = req.get("id")
        
        if method == "initialize":
            sid = str(time.time()).replace(".", "") + str(id(req))[:8]
            self.sessions[sid] = time.time()
            self._json({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "deep-web-research", "version": "1.0.0"}
                }
            }, session_id=sid)
            return
        
        sid = self.headers.get("mcp-session-id")
        if not sid or sid not in self.sessions:
            self._rpc_error(400, -32600, "Session required", None)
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
                if name == "deep_research":
                    result = do_deep_research(
                        query=args.get("query", ""),
                        focus=args.get("focus", "general"),
                        max_pages=args.get("max_pages", 10)
                    )
                elif name == "extract_page":
                    result = do_extract_page(args.get("url", ""))
                elif name == "find_contacts":
                    result = do_find_contacts(
                        query=args.get("query", ""),
                        max_results=args.get("max_results", 20)
                    )
                else:
                    self._json({
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
                            "isError": True
                        }
                    })
                    return
                
                self._json({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": str(result)}]
                    }
                })
            except Exception as e:
                log.error(f"Tool execution error: {e}", exc_info=True)
                self._json({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"Error: {str(e)}"}],
                        "isError": True
                    }
                })
            return
        
        self._rpc_error(404, -32601, f"Method not found: {method}", req_id)


def main():
    port = int(os.environ.get("PORT", DEFAULT_PORT))
    server = ThreadingHTTPServer(("0.0.0.0", port), MCPHandler)
    log.info(f"Deep Research MCP server starting on port {port}")
    print(f"Deep Research MCP server running on port {port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
