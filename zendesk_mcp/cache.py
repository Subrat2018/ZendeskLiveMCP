from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


class JsonCache:
    def __init__(self, cache_dir: Path, ttl_seconds: int) -> None:
        self.cache_dir = cache_dir
        self.ttl_seconds = ttl_seconds
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def get(self, key: str, ttl_seconds: int | None = None) -> Any | None:
        path = self._path_for(key)
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
        effective_ttl = self.ttl_seconds if ttl_seconds is None else ttl_seconds
        if time.time() - float(payload.get("stored_at", 0)) > effective_ttl:
            return None
        return payload.get("value")

    def set(self, key: str, value: Any) -> None:
        payload = {"stored_at": time.time(), "value": value}
        self._path_for(key).write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def _path_for(self, key: str) -> Path:
        safe_key = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in key)
        return self.cache_dir / f"{safe_key}.json"
