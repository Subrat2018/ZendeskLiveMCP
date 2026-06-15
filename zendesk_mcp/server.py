from __future__ import annotations

import json
import sys
from typing import Any, Callable

from . import __version__
from .app import create_report_engine


PROTOCOL_VERSION = "2024-11-05"


TOOLS = [
    {
        "name": "list_report_fields",
        "description": "List report field names. Results are metadata-cached and compact by default.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_details": {
                    "type": "boolean",
                    "default": False,
                    "description": "Return verbose field metadata only when explicitly needed.",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "build_ticket_dashboard",
        "description": (
            "Preferred tool for complete management dashboards. Fetches and reconciles every matching ticket, "
            "then produces multiple breakdowns from one shared dataset. Call this exactly once per dashboard."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "months": {"type": "integer", "minimum": 1, "default": 6},
                "dimensions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Dashboard sections, for example Status, Priority, Type, Created Month.",
                },
                "filters": {"type": "array", "items": {"type": "object"}},
                "limit_per_section": {"type": "integer", "minimum": 1, "default": 20},
            },
        },
    },
    {
        "name": "dashboard_by_field",
        "description": (
            "Create one complete reconciled grouped breakdown. "
            "For several sections, use build_ticket_dashboard."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "field_name": {"type": "string"},
                "months": {"type": "integer", "minimum": 1},
                "filters": {"type": "array", "items": {"type": "object"}},
                "limit": {"type": "integer", "minimum": 1, "default": 25},
            },
            "required": ["field_name"],
        },
    },
    {
        "name": "run_ticket_report",
        "description": (
            "Run one complete reconciled report with combined group-by fields. Do not call this repeatedly "
            "to build a multi-section dashboard; use build_ticket_dashboard."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "months": {"type": "integer", "minimum": 1},
                "filters": {"type": "array", "items": {"type": "object"}},
                "group_by": {"type": "array", "items": {"type": "string"}},
                "limit": {"type": "integer", "minimum": 1, "default": 50},
                "include_examples": {"type": "boolean", "default": False},
            },
            "required": ["group_by"],
        },
    },
    {
        "name": "search_live_tickets",
        "description": "Search live Zendesk tickets with a Zendesk search query fragment and recent date window.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "months": {"type": "integer", "minimum": 1},
                "limit": {"type": "integer", "minimum": 1, "default": 25},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_live_ticket_detail",
        "description": "Fetch one live Zendesk ticket, optionally including comments.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ticket_id": {"type": "integer"},
                "include_comments": {"type": "boolean", "default": False},
            },
            "required": ["ticket_id"],
        },
    },
]


class McpServer:
    def __init__(self) -> None:
        self._engine = None

    @property
    def engine(self) -> Any:
        if self._engine is None:
            self._engine = create_report_engine()
        return self._engine

    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        method = message.get("method")
        if method == "initialize":
            return self._response(
                message,
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "zendesk-live-mcp", "version": __version__},
                },
            )
        if method == "notifications/initialized":
            return None
        if method == "tools/list":
            return self._response(message, {"tools": TOOLS})
        if method == "tools/call":
            return self._response(message, self._call_tool(message.get("params") or {}))
        if "id" in message:
            return self._error(message, -32601, f"Unknown method: {method}")
        return None

    def _call_tool(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        arguments = params.get("arguments") or {}
        tool_map: dict[str, Callable[..., Any]] = {
            "list_report_fields": self.engine.list_report_fields,
            "build_ticket_dashboard": self.engine.build_dashboard,
            "dashboard_by_field": self.engine.dashboard_by_field,
            "run_ticket_report": self.engine.run_ticket_report,
            "search_live_tickets": self.engine.search_live_tickets,
            "get_live_ticket_detail": self.engine.get_live_ticket_detail,
        }
        if name not in tool_map:
            raise ValueError(f"Unknown tool: {name}")
        result = tool_map[name](**arguments)
        return {
            "content": [{"type": "text", "text": json.dumps(result, indent=2)}],
            "structuredContent": result,
        }

    @staticmethod
    def _response(message: dict[str, Any], result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": message.get("id"), "result": result}

    @staticmethod
    def _error(message: dict[str, Any], code: int, error_message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": message.get("id"), "error": {"code": code, "message": error_message}}


def run_stdio_server() -> None:
    server = McpServer()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message: dict[str, Any] = {}
        try:
            message = json.loads(line)
            response = server.handle(message)
        except Exception as exc:
            response = {
                "jsonrpc": "2.0",
                "id": message.get("id"),
                "error": {"code": -32000, "message": str(exc)},
            }
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
