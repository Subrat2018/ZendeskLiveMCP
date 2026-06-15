from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from zendesk_mcp.cache import JsonCache
from zendesk_mcp.config import AppConfig, ZendeskAuth
from zendesk_mcp.fields import FieldRegistry, STANDARD_FIELDS
from zendesk_mcp.reports import ReportEngine, subtract_calendar_months


class FakeZendeskClient:
    def __init__(self) -> None:
        self.request_count = 0
        self.export_calls = 0
        self.search_calls = 0
        self.tickets = [
            {
                "id": 1,
                "created_at": "2026-05-10T10:00:00Z",
                "status": "open",
                "priority": "high",
                "type": "incident",
                "custom_fields": [],
            },
            {
                "id": 2,
                "created_at": "2026-05-20T10:00:00Z",
                "status": "solved",
                "priority": "normal",
                "type": "question",
                "custom_fields": [],
            },
            {
                "id": 3,
                "created_at": "2026-06-01T10:00:00Z",
                "status": "open",
                "priority": "normal",
                "type": "incident",
                "custom_fields": [],
            },
        ]

    def count_tickets(self, query: str) -> int:
        self.request_count += 1
        return len(self.tickets)

    def search_export_tickets(self, query: str, page_size: int = 100):
        self.request_count += 1
        self.export_calls += 1
        yield from self.tickets

    def search_tickets(self, query: str, per_page: int = 100):
        self.request_count += 1
        self.search_calls += 1
        yield from self.tickets

    def get_users_many(self, ids):
        return {}

    def get_organizations_many(self, ids):
        return {}

    def get_groups_many(self, ids):
        return {}


class MismatchedZendeskClient(FakeZendeskClient):
    def count_tickets(self, query: str) -> int:
        self.request_count += 1
        return len(self.tickets) + 1


class ReportEngineTests(unittest.TestCase):
    def test_calendar_month_subtraction(self) -> None:
        from datetime import date

        self.assertEqual(subtract_calendar_months(date(2026, 6, 11), 6), date(2025, 12, 11))
        self.assertEqual(subtract_calendar_months(date(2026, 3, 31), 1), date(2026, 2, 28))

    def test_dashboard_and_followup_report_share_ticket_cache(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = AppConfig(
                auth=ZendeskAuth("https://example.zendesk.com", "user@example.com", "token"),
                export_page_size=100,
                report_cache_ttl_seconds=1800,
                cache_dir=Path(temp_dir),
            )
            client = FakeZendeskClient()
            cache = JsonCache(config.cache_dir, config.cache_ttl_seconds)
            engine = ReportEngine(client, FieldRegistry(list(STANDARD_FIELDS)), config, cache)

            dashboard = engine.build_dashboard(
                months=1,
                dimensions=["Status", "Priority", "Created Month"],
            )
            followup = engine.run_ticket_report(months=1, group_by=["Type"])

            self.assertEqual(client.search_calls, 1)
            self.assertEqual(client.export_calls, 0)
            self.assertEqual(dashboard["zendesk_api_requests"], 3)
            self.assertFalse(dashboard["cache_hit"])
            self.assertEqual(dashboard["report_mode"], "complete")
            self.assertEqual(dashboard["completeness"]["status"], "passed")
            self.assertEqual(dashboard["completeness"]["expected_count"], 3)
            self.assertEqual(dashboard["completeness"]["unique_ticket_count"], 3)
            self.assertEqual(followup["zendesk_api_requests"], 0)
            self.assertTrue(followup["cache_hit"])
            month_groups = dashboard["sections"][2]["groups"]
            self.assertEqual(month_groups[0], {"Created Month": "2026-05", "ticket_count": 2})

    def test_report_is_rejected_when_reconciliation_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = AppConfig(
                auth=ZendeskAuth("https://example.zendesk.com", "user@example.com", "token"),
                export_page_size=100,
                cache_dir=Path(temp_dir),
            )
            client = MismatchedZendeskClient()
            cache = JsonCache(config.cache_dir, config.cache_ttl_seconds)
            engine = ReportEngine(client, FieldRegistry(list(STANDARD_FIELDS)), config, cache)

            with self.assertRaisesRegex(RuntimeError, "reconciliation failed"):
                engine.build_dashboard(months=1, dimensions=["Status"])

            self.assertEqual(client.search_calls, 2)


if __name__ == "__main__":
    unittest.main()
