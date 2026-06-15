from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path


PACKAGE_ROOT = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parents[1]
)


@dataclass(frozen=True)
class ZendeskAuth:
    base_url: str
    email: str
    api_token: str


@dataclass(frozen=True)
class AppConfig:
    auth: ZendeskAuth
    default_months: int = 6
    max_months: int = 12
    export_page_size: int = 100
    report_cache_ttl_seconds: int = 1800
    request_delay_ms: int = 100
    timeout_seconds: int = 60
    cache_ttl_seconds: int = 86400
    cache_dir: Path = PACKAGE_ROOT / ".cache"


def load_config(config_path: str | Path | None = None) -> AppConfig:
    load_dotenv(PACKAGE_ROOT / ".env")
    load_dotenv(Path.cwd() / ".env")

    settings = {
        "default_months": 6,
        "max_months": 12,
        "export_page_size": 100,
        "report_cache_ttl_seconds": 1800,
        "request_delay_ms": 100,
        "timeout_seconds": 60,
        "cache_ttl_seconds": 86400,
    }
    path = Path(config_path) if config_path else PACKAGE_ROOT / "config.json"
    if path.exists():
        with path.open("r", encoding="utf-8") as handle:
            settings.update(json.load(handle))

    base_url = os.environ.get("ZENDESK_BASE_URL", "").strip()
    subdomain = os.environ.get("ZENDESK_SUBDOMAIN", "").strip()
    if not base_url and subdomain:
        base_url = f"https://{subdomain}.zendesk.com"

    email = os.environ.get("ZENDESK_EMAIL", "").strip()
    api_token = os.environ.get("ZENDESK_API_TOKEN", "").strip()

    missing = []
    if not base_url:
        missing.append("ZENDESK_SUBDOMAIN or ZENDESK_BASE_URL")
    if not email:
        missing.append("ZENDESK_EMAIL")
    if not api_token:
        missing.append("ZENDESK_API_TOKEN")
    if missing:
        joined = ", ".join(missing)
        raise RuntimeError(f"Missing Zendesk configuration: {joined}")

    return AppConfig(
        auth=ZendeskAuth(base_url=base_url, email=email, api_token=api_token),
        default_months=int(settings["default_months"]),
        max_months=int(settings["max_months"]),
        export_page_size=min(max(int(settings["export_page_size"]), 100), 500),
        report_cache_ttl_seconds=int(settings["report_cache_ttl_seconds"]),
        request_delay_ms=int(settings["request_delay_ms"]),
        timeout_seconds=int(settings["timeout_seconds"]),
        cache_ttl_seconds=int(settings["cache_ttl_seconds"]),
    )


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)
