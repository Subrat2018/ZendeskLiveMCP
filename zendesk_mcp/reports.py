from __future__ import annotations

import calendar
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from itertools import product
import time
from typing import Any

from .cache import JsonCache
from .config import AppConfig
from .fields import FieldRegistry, ReportField, extract_field_values
from .zendesk_client import ZendeskClient


@dataclass(frozen=True)
class FieldFilter:
    field: str
    operator: str
    value: Any = None


class ReportEngine:
    def __init__(self, client: ZendeskClient, registry: FieldRegistry, config: AppConfig, cache: JsonCache) -> None:
        self.client = client
        self.registry = registry
        self.config = config
        self.cache = cache

    def list_report_fields(self, include_details: bool = False) -> dict[str, Any]:
        fields = self.registry.list_fields()
        if include_details:
            return {"field_count": len(fields), "fields": fields}
        return {
            "field_count": len(fields),
            "standard_fields": [field["name"] for field in fields if field["kind"] == "standard"],
            "custom_fields": [field["name"] for field in fields if field["kind"] == "custom"],
            "recommended_grouping_fields": [
                field["name"] for field in fields if field["recommended_for_grouping"]
            ],
        }

    def dashboard_by_field(
        self,
        field_name: str,
        months: int | None = None,
        filters: list[dict[str, Any]] | None = None,
        limit: int = 25,
    ) -> dict[str, Any]:
        return self.run_ticket_report(
            months=months,
            filters=filters or [],
            group_by=[field_name],
            limit=limit,
        )

    def run_ticket_report(
        self,
        months: int | None,
        filters: list[dict[str, Any]] | None = None,
        group_by: list[str] | None = None,
        limit: int = 50,
        include_examples: bool = False,
    ) -> dict[str, Any]:
        if not group_by:
            raise ValueError("group_by must contain at least one field name")
        request_count_before = self.client.request_count
        started_at = time.monotonic()
        resolved_group_fields = [self.registry.resolve(field_name) for field_name in group_by]
        filters = filters or []
        resolved_filters = [self._resolve_filter(raw_filter) for raw_filter in filters]
        date_range = self._date_range(months)
        tickets, fetch_meta = self._fetch_complete_tickets(date_range)
        self._resolve_names_for_tickets(tickets, resolved_group_fields + [item[0] for item in resolved_filters])
        filtered = [ticket for ticket in tickets if self._matches_filters(ticket, resolved_filters)]
        rows = self._aggregate_rows(filtered, resolved_group_fields, limit, include_examples)

        return {
            "title": self._title(resolved_group_fields, date_range),
            "date_range": date_range,
            "total_tickets_fetched": len(tickets),
            "total_tickets_matched": len(filtered),
            "group_by": [field.name for field in resolved_group_fields],
            "filters": filters,
            "groups": rows,
            "report_mode": "complete",
            "completeness": fetch_meta,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "data_freshness_note": (
                "Complete relative to Zendesk Search at generation time. "
                "Zendesk may take a few minutes to index newly created or changed records."
            ),
            "cache_hit": fetch_meta["cache_hit"],
            "zendesk_api_requests": self.client.request_count - request_count_before,
            "elapsed_seconds": round(time.monotonic() - started_at, 2),
        }

    def build_dashboard(
        self,
        months: int | None = None,
        dimensions: list[str] | None = None,
        filters: list[dict[str, Any]] | None = None,
        limit_per_section: int = 20,
    ) -> dict[str, Any]:
        request_count_before = self.client.request_count
        started_at = time.monotonic()
        dimensions = dimensions or ["Status", "Priority", "Type", "Created Month"]
        resolved_dimensions = [self.registry.resolve(field_name) for field_name in dimensions]
        filters = filters or []
        resolved_filters = [self._resolve_filter(raw_filter) for raw_filter in filters]
        date_range = self._date_range(months)
        tickets, fetch_meta = self._fetch_complete_tickets(date_range)
        self._resolve_names_for_tickets(tickets, resolved_dimensions + [item[0] for item in resolved_filters])
        filtered = [ticket for ticket in tickets if self._matches_filters(ticket, resolved_filters)]

        sections = []
        for field in resolved_dimensions:
            sections.append(
                {
                    "field": field.name,
                    "groups": self._aggregate_rows(filtered, [field], limit_per_section, include_examples=False),
                }
            )

        return {
            "title": f"Zendesk Ticket Dashboard - Last {date_range['months']} Months",
            "date_range": date_range,
            "total_tickets_fetched": len(tickets),
            "total_tickets_matched": len(filtered),
            "filters": filters,
            "dimensions": [field.name for field in resolved_dimensions],
            "sections": sections,
            "report_mode": "complete",
            "completeness": fetch_meta,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "data_freshness_note": (
                "Complete relative to Zendesk Search at generation time. "
                "Zendesk may take a few minutes to index newly created or changed records."
            ),
            "cache_hit": fetch_meta["cache_hit"],
            "zendesk_api_requests": self.client.request_count - request_count_before,
            "elapsed_seconds": round(time.monotonic() - started_at, 2),
        }

    def search_live_tickets(self, query: str, months: int | None = None, limit: int = 25) -> dict[str, Any]:
        date_range = self._date_range(months)
        zendesk_query = self._base_query(date_range)
        if query.strip():
            zendesk_query = f"{zendesk_query} {query.strip()}"
        tickets = []
        for ticket in self.client.search_tickets(zendesk_query):
            tickets.append(compact_ticket(ticket))
            if len(tickets) >= limit:
                break
        return {"query": zendesk_query, "ticket_count": len(tickets), "tickets": tickets}

    def get_live_ticket_detail(self, ticket_id: int, include_comments: bool = False) -> dict[str, Any]:
        ticket = self.client.get_ticket(ticket_id)
        payload = {"ticket": ticket}
        if include_comments:
            payload["comments"] = self.client.get_ticket_comments(ticket_id)
        return payload

    def _fetch_complete_tickets(
        self, date_range: dict[str, str]
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        query = self._base_query(date_range)
        cache_key = f"complete_report_{date_range['from']}_{date_range['to']}"
        cached = self.cache.get(cache_key, ttl_seconds=self.config.report_cache_ttl_seconds)
        if isinstance(cached, dict) and isinstance(cached.get("tickets"), list):
            tickets = cached["tickets"]
            expected_count = int(cached.get("expected_count", len(tickets)))
            unique_count = len({ticket.get("id") for ticket in tickets})
            if expected_count == unique_count == len(tickets):
                return tickets, {
                    "status": "passed",
                    "expected_count": expected_count,
                    "exported_count": len(tickets),
                    "unique_ticket_count": unique_count,
                    "duplicate_ticket_count": 0,
                    "page_size": self.config.export_page_size,
                    "fetch_strategy": "cached reconciled dataset",
                    "cache_hit": True,
                }

        last_result: tuple[int, int, int] | None = None
        for attempt in range(1, 3):
            expected_before = self.client.count_tickets(query)
            tickets_by_id: dict[int, dict[str, Any]] = {}
            exported_count = 0
            start_date = date.fromisoformat(date_range["from"])
            end_exclusive = date.fromisoformat(date_range["to"]) + timedelta(days=1)
            for ticket in self._download_complete_interval(start_date, end_exclusive, expected_before):
                ticket_id = int(ticket.get("id") or 0)
                if not ticket_id:
                    continue
                exported_count += 1
                tickets_by_id[ticket_id] = ticket
            expected_after = self.client.count_tickets(query)
            unique_count = len(tickets_by_id)
            duplicate_count = exported_count - unique_count
            last_result = (expected_before, expected_after, unique_count)

            if expected_before == expected_after == unique_count:
                tickets = list(tickets_by_id.values())
                self.cache.set(
                    cache_key,
                    {
                        "expected_count": expected_after,
                        "tickets": tickets,
                    },
                )
                return tickets, {
                    "status": "passed",
                    "expected_count": expected_after,
                    "exported_count": exported_count,
                    "unique_ticket_count": unique_count,
                    "duplicate_ticket_count": duplicate_count,
                    "page_size": self.config.export_page_size,
                    "fetch_strategy": "date-sliced search with cursor-export fallback",
                    "cache_hit": False,
                    "reconciliation_attempt": attempt,
                }

        expected_before, expected_after, unique_count = last_result or (0, 0, 0)
        raise RuntimeError(
            "Zendesk report reconciliation failed after two attempts: "
            f"count_before={expected_before}, count_after={expected_after}, "
            f"unique_tickets={unique_count}. No management report was generated."
        )

    def _download_complete_interval(
        self,
        start_date: date,
        end_exclusive: date,
        expected_count: int,
    ) -> list[dict[str, Any]]:
        query = self._interval_query(start_date, end_exclusive)
        if expected_count <= 1000:
            return list(self.client.search_tickets(query, per_page=100))

        interval_days = (end_exclusive - start_date).days
        if interval_days <= 1:
            return list(
                self.client.search_export_tickets(
                    query,
                    page_size=self.config.export_page_size,
                )
            )

        midpoint = start_date + timedelta(days=max(interval_days // 2, 1))
        left_query = self._interval_query(start_date, midpoint)
        right_query = self._interval_query(midpoint, end_exclusive)
        left_count = self.client.count_tickets(left_query)
        right_count = self.client.count_tickets(right_query)
        if left_count + right_count != expected_count:
            raise RuntimeError(
                "Zendesk search count changed while splitting the report window: "
                f"parent={expected_count}, child_total={left_count + right_count}"
            )
        return self._download_complete_interval(
            start_date,
            midpoint,
            left_count,
        ) + self._download_complete_interval(
            midpoint,
            end_exclusive,
            right_count,
        )

    def _aggregate_rows(
        self,
        tickets: list[dict[str, Any]],
        group_fields: list[ReportField],
        limit: int,
        include_examples: bool,
    ) -> list[dict[str, Any]]:
        counts: Counter[tuple[str, ...]] = Counter()
        examples: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        for ticket in tickets:
            grouped_values = [self._resolved_values(ticket, field) for field in group_fields]
            for combo in product(*grouped_values):
                counts[tuple(combo)] += 1
                if include_examples:
                    examples.setdefault(tuple(combo), [])
                    if len(examples[tuple(combo)]) < 3:
                        examples[tuple(combo)].append(compact_ticket(ticket))

        rows = []
        for key, ticket_count in counts.most_common(max(limit, 1)):
            row = {group_fields[index].name: value for index, value in enumerate(key)}
            row["ticket_count"] = ticket_count
            if include_examples:
                row["examples"] = examples.get(key, [])
            rows.append(row)
        return rows

    def _base_query(self, date_range: dict[str, str]) -> str:
        end_exclusive = date.fromisoformat(date_range["to"]) + timedelta(days=1)
        return self._interval_query(date.fromisoformat(date_range["from"]), end_exclusive)

    @staticmethod
    def _interval_query(start_date: date, end_exclusive: date) -> str:
        return f"created>={start_date.isoformat()} created<{end_exclusive.isoformat()}"

    def _resolve_filter(self, raw_filter: dict[str, Any]) -> tuple[ReportField, str, Any]:
        return (
            self.registry.resolve(str(raw_filter.get("field", ""))),
            str(raw_filter.get("operator", "equals")).lower(),
            raw_filter.get("value"),
        )

    def _matches_filters(self, ticket: dict[str, Any], filters: list[tuple[ReportField, str, Any]]) -> bool:
        for field, operator, expected in filters:
            values = [value.lower() for value in self._resolved_values(ticket, field)]
            expected_values = expected if isinstance(expected, list) else [expected]
            expected_values = [str(value).lower() for value in expected_values]
            if operator == "equals" and not any(value == item for value in values for item in expected_values):
                return False
            if operator == "contains" and not any(item in value for value in values for item in expected_values):
                return False
            if operator == "in" and not any(value in expected_values for value in values):
                return False
            if operator == "not_equals" and any(value == item for value in values for item in expected_values):
                return False
            if operator == "not_in" and any(value in expected_values for value in values):
                return False
            if operator == "exists" and values == ["unspecified"]:
                return False
            if operator == "missing" and values != ["unspecified"]:
                return False
        return True

    def _resolved_values(self, ticket: dict[str, Any], field: ReportField) -> list[str]:
        raw_values = extract_field_values(ticket, field)
        if field.resolver:
            lookup_key = f"_{field.resolver}_names"
            lookup = ticket.get(lookup_key, {})
            return [lookup.get(str(value), str(value)) for value in raw_values]
        return [str(value) for value in raw_values]

    def _resolve_names_for_tickets(self, tickets: list[dict[str, Any]], fields: list[ReportField]) -> None:
        resolver_fields = [field for field in fields if field.resolver and field.path]
        if not resolver_fields or not tickets:
            return
        ids_by_resolver: dict[str, set[int]] = {"user": set(), "organization": set(), "group": set()}
        for ticket in tickets:
            for field in resolver_fields:
                value = ticket.get(field.path or "")
                if value:
                    ids_by_resolver[field.resolver or ""].add(int(value))
        lookups = {
            "user": self._resolve_cached_many("users", ids_by_resolver["user"], self.client.get_users_many),
            "organization": self._resolve_cached_many(
                "organizations", ids_by_resolver["organization"], self.client.get_organizations_many
            ),
            "group": self._resolve_cached_many("groups", ids_by_resolver["group"], self.client.get_groups_many),
        }
        for ticket in tickets:
            ticket["_user_names"] = {item_id: item.get("name", item_id) for item_id, item in lookups["user"].items()}
            ticket["_organization_names"] = {
                item_id: item.get("name", item_id) for item_id, item in lookups["organization"].items()
            }
            ticket["_group_names"] = {item_id: item.get("name", item_id) for item_id, item in lookups["group"].items()}

    def _resolve_cached_many(self, cache_key: str, ids: set[int], loader: Any) -> dict[str, dict[str, Any]]:
        cached = self.cache.get(cache_key) or {}
        missing = [item_id for item_id in ids if str(item_id) not in cached]
        if missing:
            cached.update(loader(missing))
            self.cache.set(cache_key, cached)
        return {str(item_id): cached.get(str(item_id), {"id": item_id, "name": str(item_id)}) for item_id in ids}

    def _date_range(self, months: int | None) -> dict[str, str]:
        requested_months = months or self.config.default_months
        if requested_months > self.config.max_months:
            raise ValueError(f"months cannot exceed configured max_months={self.config.max_months}")
        today = datetime.now(timezone.utc).date()
        start = subtract_calendar_months(today, requested_months)
        return {"from": start.isoformat(), "to": today.isoformat(), "months": str(requested_months)}

    @staticmethod
    def _title(fields: list[ReportField], date_range: dict[str, str]) -> str:
        grouped = ", ".join(field.name for field in fields)
        return f"Tickets by {grouped} - Last {date_range['months']} Months"



def compact_ticket(ticket: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": ticket.get("id"),
        "subject": ticket.get("subject"),
        "status": ticket.get("status"),
        "priority": ticket.get("priority"),
        "created_at": ticket.get("created_at"),
        "updated_at": ticket.get("updated_at"),
        "assignee_id": ticket.get("assignee_id"),
        "requester_id": ticket.get("requester_id"),
        "organization_id": ticket.get("organization_id"),
        "url": ticket.get("url"),
    }


def subtract_calendar_months(value: date, months: int) -> date:
    zero_based_month = value.month - 1 - months
    year = value.year + zero_based_month // 12
    month = zero_based_month % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)
