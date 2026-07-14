#!/usr/bin/env python3
"""Database Connector MCP Server - SQL/Postgres"""
import json, logging, os, time, subprocess, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("db_mcp")
DEFAULT_PORT = 8916

TOOLS = [
    {
        "name": "db_query",
        "description": "Execute a SQL query against a configured database connection.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "SQL query to execute"},
                "connection": {"type": "string", "default": "default", "description": "Connection name"}
            },
            "required": ["query"]
        }
    },
    {
        "name": "db_list_tables",
        "description": "List all tables in the connected database.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "connection": {"type": "string", "default": "default", "description": "Connection name"}
            },
            "required": []
        }
    },
    {
        "name": "db_describe_table",
        "description": "Get schema information for a specific table.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "table": {"type": "string", "description": "Table name"},
                "connection": {"type": "string", "default": "default", "description": "Connection name"}
            },
            "required": ["table"]
        }
    }
]
class DBEngine:
    def __init__(self):
        self._ensure_deps()
        self.connections = {}
        self._load_connections()

    def _ensure_deps(self):
        try:
            import psycopg2
        except ImportError:
            subprocess.run([sys.executable, "-m", "pip", "install", "psycopg2-binary"], check=True)

    def _load_connections(self):
        # Load from environment or config file
        import json
        config_path = "/tmp/db_connections.json"
        if os.path.exists(config_path):
            with open(config_path) as f:
                self.connections = json.load(f)
        else:
            # Default to environment variables
            dsn = os.environ.get("DATABASE_URL", "")
            if dsn:
                self.connections["default"] = {"dsn": dsn}

    def get_connection(self, name="default"):
        import psycopg2
        if name not in self.connections:
            raise ValueError(f"Connection {name} not configured")
        config = self.connections[name]
        if "dsn" in config:
            return psycopg2.connect(config["dsn"])
        return psycopg2.connect(**config)

    def query(self, sql, connection="default"):
        conn = self.get_connection(connection)
        try:
            cur = conn.cursor()
            cur.execute(sql)
            if cur.description:
                columns = [desc[0] for desc in cur.description]
                rows = cur.fetchall()
                return {"columns": columns, "rows": [list(r) for r in rows[:100]]}
            return {"status": "success", "message": f"Query executed"}
        finally:
            conn.close()

    def list_tables(self, connection="default"):
        conn = self.get_connection(connection)
        try:
            cur = conn.cursor()
            cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")
            tables = [r[0] for r in cur.fetchall()]
            return {"tables": tables}
        finally:
            conn.close()

    def describe_table(self, table, connection="default"):
        conn = self.get_connection(connection)
        try:
            cur = conn.cursor()
            cur.execute(f"SELECT column_name, data_type, is_nullable FROM information_schema.columns WHERE table_name = '{table}'")
            columns = [{"name": r[0], "type": r[1], "nullable": r[2]} for r in cur.fetchall()]
            return {"table": table, "columns": columns}
        finally:
            conn.close()