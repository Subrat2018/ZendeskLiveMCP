from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from typing import Any

from .cache import JsonCache
from .zendesk_client import ZendeskClient


@dataclass(frozen=True)
class ReportField:
    name: str
    kind: str
    value_type: str
    path: str | None = None
    zendesk_field_id: int | None = None
    resolver: str | None = None
    multi_value: bool = False
    options: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        grouping_types = {
            "dropdown",
            "multiselect",
            "checkbox",
            "status",
            "priority",
            "type",
            "user",
            "organization",
            "group",
            "tagger",
            "custom_status",
            "tickettype",
        }
        return {
            "name": self.name,
            "kind": self.kind,
            "value_type": self.value_type,
            "path": self.path,
            "zendesk_field_id": self.zendesk_field_id,
            "resolver": self.resolver,
            "multi_value": self.multi_value,
            "recommended_for_grouping": self.value_type in grouping_types,
        }


STANDARD_FIELDS = [
    ReportField("Ticket ID", "standard", "integer", path="id"),
    ReportField("Subject", "standard", "text", path="subject"),
    ReportField("Status", "standard", "status", path="status"),
    ReportField("Priority", "standard", "priority", path="priority"),
    ReportField("Type", "standard", "type", path="type"),
    ReportField("Assignee", "standard", "user", path="assignee_id", resolver="user"),
    ReportField("Requester", "standard", "user", path="requester_id", resolver="user"),
    ReportField("Submitter", "standard", "user", path="submitter_id", resolver="user"),
    ReportField("Customer", "standard", "organization", path="organization_id", resolver="organization"),
    ReportField("Organization", "standard", "organization", path="organization_id", resolver="organization"),
    ReportField("Group", "standard", "group", path="group_id", resolver="group"),
    ReportField("Brand", "standard", "integer", path="brand_id"),
    ReportField("Tags", "standard", "tag", path="tags", multi_value=True),
    ReportField("Created", "standard", "datetime", path="created_at"),
    ReportField("Created Month", "standard", "month", path="created_at"),
    ReportField("Updated", "standard", "datetime", path="updated_at"),
    ReportField("Updated Month", "standard", "month", path="updated_at"),
]


class FieldRegistry:
    def __init__(self, fields: list[ReportField]) -> None:
        self.fields = fields
        self._by_normalized = {}
        for report_field in fields:
            self._by_normalized.setdefault(normalize(report_field.name), report_field)
            if report_field.kind == "custom":
                self._by_normalized.setdefault(normalize(f"{report_field.name} custom"), report_field)

    @classmethod
    def load(cls, client: ZendeskClient, cache: JsonCache) -> "FieldRegistry":
        cached = cache.get("ticket_fields")
        if cached is None:
            cached = client.get_ticket_fields()
            cache.set("ticket_fields", cached)
        fields = list(STANDARD_FIELDS)
        for zendesk_field in cached:
            title = zendesk_field.get("title") or zendesk_field.get("raw_title")
            field_id = zendesk_field.get("id")
            if not title or not field_id:
                continue
            options = {}
            for option in zendesk_field.get("custom_field_options") or zendesk_field.get("system_field_options") or []:
                value = option.get("value")
                name = option.get("name") or option.get("raw_name") or value
                if value is not None:
                    options[str(value)] = str(name)
            fields.append(
                ReportField(
                    name=str(title),
                    kind="custom",
                    value_type=str(zendesk_field.get("type") or "unknown"),
                    zendesk_field_id=int(field_id),
                    multi_value=bool(zendesk_field.get("type") == "multiselect"),
                    options=options,
                )
            )
        return cls(fields)

    def list_fields(self) -> list[dict[str, Any]]:
        return [field.as_dict() for field in sorted(self.fields, key=lambda item: item.name.lower())]

    def resolve(self, field_name: str) -> ReportField:
        key = normalize(field_name)
        if key in self._by_normalized:
            return self._by_normalized[key]
        matches = difflib.get_close_matches(key, self._by_normalized.keys(), n=5, cutoff=0.55)
        if len(matches) == 1:
            return self._by_normalized[matches[0]]
        if matches:
            suggestions = [self._by_normalized[match].name for match in matches]
            raise ValueError(f"Ambiguous field '{field_name}'. Did you mean: {', '.join(suggestions)}?")
        raise ValueError(f"Unknown report field '{field_name}'. Use list_report_fields to see available fields.")


def extract_field_values(ticket: dict[str, Any], field: ReportField) -> list[Any]:
    if field.kind == "standard":
        value = ticket.get(field.path or "")
    else:
        value = None
        for custom_field in ticket.get("custom_fields") or []:
            if int(custom_field.get("id") or 0) == field.zendesk_field_id:
                value = custom_field.get("value")
                break

    if value in (None, "", []):
        return ["Unspecified"]
    if field.multi_value and isinstance(value, list):
        return [normalize_display_value(item, field) for item in value] or ["Unspecified"]
    if field.multi_value and isinstance(value, str) and "," in value:
        return [normalize_display_value(item.strip(), field) for item in value.split(",") if item.strip()]
    return [normalize_display_value(value, field)]


def normalize_display_value(value: Any, field: ReportField) -> str:
    text = str(value)
    if field.value_type == "month":
        return text[:7] if len(text) >= 7 else text
    if field.options.get(text):
        text = field.options[text]
    return text.split("::")[-1] if "::" in text else text


def normalize(value: str) -> str:
    return " ".join(value.strip().lower().replace("_", " ").replace("-", " ").split())
