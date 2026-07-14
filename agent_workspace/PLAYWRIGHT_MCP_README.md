# Playwright MCP Server

A lightweight MCP server that exposes browser automation capabilities via Playwright. Runs on port **8911** by default and speaks the MCP protocol over HTTP.

## Quick Start

```bash
# 1. Install dependencies
pip install -r requirements_playwright_mcp.txt

# 2. Install Playwright browsers (one-time)
playwright install chromium

# 3. Start the server
python playwright_mcp_server.py

# 4. Register with the MCP host
# The server exposes /mcp on http://127.0.0.1:8911
```

## Tools

| Tool | Description | Parameters |
|---|---|---|
| `fetch_dynamic` | Render JS-heavy pages and extract body text | `url` (str), `wait_until` (str, optional) |
| `take_screenshot` | Capture page screenshots | `url` (str), `full_page` (bool, default false), `viewport_width` (int, optional), `viewport_height` (int, optional) |
| `evaluate_js` | Run arbitrary JavaScript in the page context | `url` (str), `script` (str) |
| `get_links` | Extract all `<a>` links from a page | `url` (str) |

## Usage Examples

### Fetch dynamic content
```json
{
  "name": "fetch_dynamic",
  "arguments": {
    "url": "https://example.com"
  }
}
```

### Take a full-page screenshot
```json
{
  "name": "take_screenshot",
  "arguments": {
    "url": "https://example.com",
    "full_page": true
  }
}
```

### Evaluate JavaScript
```json
{
  "name": "evaluate_js",
  "arguments": {
    "url": "https://example.com",
    "script": "document.title"
  }
}
```

### Extract links
```json
{
  "name": "get_links",
  "arguments": {
    "url": "https://example.com"
  }
}
```

## Configuration

| Environment Variable | Default | Description |
|---|---|---|
| `PORT` | 8911 | HTTP port the server listens on |

## Session Management

- Each browser session is created per request and cleaned up automatically.
- A background thread prunes stale sessions every 5 minutes.
- The server handles SIGTERM/SIGINT for graceful shutdown, closing all open browser contexts.

## Requirements

- Python 3.8+
- `playwright>=1.40.0` (plus Chromium browser)

## File Structure

```
agent_workspace/
├── playwright_mcp_server.py      # MCP server implementation
├── requirements_playwright_mcp.txt  # Dependencies
└── PLAYWRIGHT_MCP_README.md        # This file
```
