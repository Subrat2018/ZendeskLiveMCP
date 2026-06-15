from __future__ import annotations

from .cache import JsonCache
from .config import load_config
from .fields import FieldRegistry
from .reports import ReportEngine
from .zendesk_client import ZendeskClient


def create_report_engine() -> ReportEngine:
    config = load_config()
    cache = JsonCache(config.cache_dir, config.cache_ttl_seconds)
    client = ZendeskClient(config)
    registry = FieldRegistry.load(client, cache)
    return ReportEngine(client, registry, config, cache)
