"""Web search tool - powered by DuckDuckGo via ddgs (no API key needed).

Usage:
    from web_search import search, fetch_url

    results = search("your query here", max_results=5)
    content = fetch_url("https://example.com", max_length=5000)
"""

import sys
import re

sys.path.insert(0, "/tmp/search_venv/lib/python3.14/site-packages")
from ddgs import DDGS


def search(query, max_results=10):
    with DDGS() as ddgs:
        raw = list(ddgs.text(query, max_results=min(max_results, 20)))
        return [{"title": r.get("title", ""), "url": r.get("href", ""), "snippet": r.get("body", "")} for r in raw]


def fetch_url(url, max_length=10000):
    with DDGS() as ddgs:
        try:
            raw = ddgs.fetch(url)
            title = ""
            if "<title>" in raw[:500]:
                title = raw.split("<title>")[1].split("</title>")[0] if "</title>" in raw else ""
            clean = re.sub(r"<[^>]+>", " ", raw)
            clean = re.sub(r"\s+", " ", clean).strip()
            return {"url": url, "title": title, "text": clean[:max_length], "truncated": len(clean) > max_length}
        except Exception as e:
            return {"url": url, "title": "", "text": str(e), "truncated": False}


def search_and_summarize(query, max_results=5):
    results = search(query, max_results)
    if not results:
        return "No results found."
    lines = [f'Search results for: "{query}"']
    lines.append("")
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r['title']}")
        lines.append(f"   URL: {r['url']}")
        lines.append(f"   {r['snippet'][:200]}")
        lines.append("")
    return "\n".join(lines)
