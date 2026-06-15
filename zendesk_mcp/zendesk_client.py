from __future__ import annotations

import base64
import json
import time
from threading import Lock
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlparse
from urllib.request import Request, urlopen

from .config import AppConfig


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36 ZendeskLiveMCP/0.1"
)


class ZendeskClient:
    def __init__(self, config: AppConfig, max_retries: int = 6) -> None:
        self.base_url = config.auth.base_url.rstrip("/") + "/"
        self.timeout = config.timeout_seconds
        self.max_retries = max_retries
        self.request_delay = max(config.request_delay_ms, 0) / 1000
        self._request_count = 0
        self._request_count_lock = Lock()
        raw_token = f"{config.auth.email}/token:{config.auth.api_token}".encode("utf-8")
        self.auth_header = "Basic " + base64.b64encode(raw_token).decode("ascii")

    def get_json(self, path_or_url: str) -> dict[str, Any]:
        return self._request_json(self._absolute_url(path_or_url))

    def iter_collection(self, path: str, collection_key: str) -> Iterable[dict[str, Any]]:
        url = self._absolute_url(path)
        while url:
            payload = self.get_json(url)
            for item in payload.get(collection_key, []):
                yield item
            url = self._next_page_url(payload)

    def search_export_tickets(self, query: str, page_size: int = 100) -> Iterable[dict[str, Any]]:
        params = urlencode({"query": query, "filter[type]": "ticket", "page[size]": page_size})
        yield from self.iter_collection(f"/api/v2/search/export.json?{params}", "results")

    def search_tickets(self, query: str, per_page: int = 100) -> Iterable[dict[str, Any]]:
        params = urlencode({"query": f"type:ticket {query}", "per_page": min(max(per_page, 1), 100)})
        yield from self.iter_collection(f"/api/v2/search.json?{params}", "results")

    def count_tickets(self, query: str) -> int:
        params = urlencode({"query": f"type:ticket {query}"})
        payload = self.get_json(f"/api/v2/search/count.json?{params}")
        return int(payload.get("count") or 0)

    def get_ticket(self, ticket_id: int) -> dict[str, Any]:
        return self.get_json(f"/api/v2/tickets/{ticket_id}.json").get("ticket", {})

    def get_ticket_comments(self, ticket_id: int) -> list[dict[str, Any]]:
        return list(self.iter_collection(f"/api/v2/tickets/{ticket_id}/comments.json", "comments"))

    def get_ticket_fields(self) -> list[dict[str, Any]]:
        return list(self.iter_collection("/api/v2/ticket_fields.json", "ticket_fields"))

    @property
    def request_count(self) -> int:
        with self._request_count_lock:
            return self._request_count

    def get_users_many(self, user_ids: Iterable[int]) -> dict[str, dict[str, Any]]:
        ids = [str(int(user_id)) for user_id in set(user_ids) if user_id]
        return self._get_show_many("/api/v2/users/show_many.json", "users", ids)

    def get_organizations_many(self, organization_ids: Iterable[int]) -> dict[str, dict[str, Any]]:
        ids = [str(int(org_id)) for org_id in set(organization_ids) if org_id]
        return self._get_show_many("/api/v2/organizations/show_many.json", "organizations", ids)

    def get_groups_many(self, group_ids: Iterable[int]) -> dict[str, dict[str, Any]]:
        ids = [str(int(group_id)) for group_id in set(group_ids) if group_id]
        return self._get_show_many("/api/v2/groups/show_many.json", "groups", ids)

    def _get_show_many(self, path: str, collection_key: str, ids: list[str]) -> dict[str, dict[str, Any]]:
        resolved: dict[str, dict[str, Any]] = {}
        for start in range(0, len(ids), 100):
            chunk = ids[start : start + 100]
            if not chunk:
                continue
            payload = self.get_json(f"{path}?{urlencode({'ids': ','.join(chunk)})}")
            for item in payload.get(collection_key, []):
                resolved[str(item.get("id"))] = item
        return resolved

    def _request_json(self, url: str) -> dict[str, Any]:
        body = self._request_bytes(url)
        return json.loads(body.decode("utf-8"))

    def _request_bytes(self, url: str) -> bytes:
        if self.request_delay:
            time.sleep(self.request_delay)
        for attempt in range(self.max_retries + 1):
            with self._request_count_lock:
                self._request_count += 1
            request = Request(
                url,
                headers={
                    "Authorization": self.auth_header,
                    "Accept": "application/json",
                    "User-Agent": USER_AGENT,
                },
            )
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    return response.read()
            except HTTPError as exc:
                if exc.code == 429 or 500 <= exc.code <= 599:
                    self._sleep_before_retry(exc, attempt)
                    continue
                details = exc.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"Zendesk request failed: HTTP {exc.code} {url}\n{details}") from exc
            except URLError as exc:
                if attempt < self.max_retries:
                    self._sleep_before_retry(None, attempt)
                    continue
                raise RuntimeError(f"Zendesk request failed: {url}\n{exc}") from exc
        raise RuntimeError(f"Zendesk request failed after retries: {url}")

    def _absolute_url(self, path_or_url: str) -> str:
        parsed = urlparse(path_or_url)
        if parsed.scheme and parsed.netloc:
            return path_or_url
        return urljoin(self.base_url, path_or_url.lstrip("/"))

    @staticmethod
    def _next_page_url(payload: dict[str, Any]) -> str | None:
        if payload.get("end_of_stream"):
            return None
        links = payload.get("links") or {}
        if links.get("next"):
            return links["next"]
        if payload.get("after_url"):
            return payload["after_url"]
        if payload.get("next_page"):
            return payload["next_page"]
        return None

    @staticmethod
    def _sleep_before_retry(exc: HTTPError | None, attempt: int) -> None:
        retry_after = exc.headers.get("Retry-After") if exc is not None else None
        if retry_after and retry_after.isdigit():
            sleep_for = int(retry_after)
        else:
            sleep_for = min(2**attempt, 60)
        time.sleep(max(sleep_for, 1))
