from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .app import create_report_engine
from .server import run_stdio_server


def main() -> None:
    parser = argparse.ArgumentParser(description="Live Zendesk MCP reporting server")
    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser("serve", help="Run MCP stdio server")
    subparsers.add_parser("list-fields", help="Fetch and print available report fields from live Zendesk")

    report_parser = subparsers.add_parser("report", help="Run a local live report for verification")
    report_parser.add_argument("--field", required=True, help="Field to group by, for example Version")
    report_parser.add_argument("--months", type=int, default=6)
    report_parser.add_argument("--limit", type=int, default=25)
    report_parser.add_argument(
        "--filter",
        action="append",
        default=[],
        help="Filter in Field=Value format. Can be supplied multiple times.",
    )

    search_parser = subparsers.add_parser("search", help="Run a compact live Zendesk search")
    search_parser.add_argument("query", help="Zendesk search fragment, for example priority:high status<solved")
    search_parser.add_argument("--months", type=int, default=3)
    search_parser.add_argument("--limit", type=int, default=25)

    args = parser.parse_args()
    if args.command in (None, "serve"):
        run_stdio_server()
        return

    engine = create_report_engine()
    if args.command == "list-fields":
        print_json(engine.list_report_fields())
    elif args.command == "report":
        filters = parse_filters(args.filter)
        print_json(
            engine.dashboard_by_field(
                args.field,
                months=args.months,
                filters=filters,
                limit=args.limit,
            )
        )
    elif args.command == "search":
        print_json(engine.search_live_tickets(args.query, months=args.months, limit=args.limit))
    else:
        parser.print_help()


def parse_filters(raw_filters: list[str]) -> list[dict[str, Any]]:
    filters = []
    for raw_filter in raw_filters:
        if "=" not in raw_filter:
            raise SystemExit(f"Invalid filter '{raw_filter}'. Use Field=Value format.")
        field, value = raw_filter.split("=", 1)
        filters.append({"field": field.strip(), "operator": "contains", "value": value.strip()})
    return filters


def print_json(payload: Any) -> None:
    json.dump(payload, sys.stdout, indent=2)
    print()
