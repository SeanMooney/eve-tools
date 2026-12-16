from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .output import atomic_text_writer
from .paths import cache_dir, private_directory


class MetadataCache:
    """Small persistent JSON cache for public/static ESI metadata."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or cache_dir() / "metadata-cache.json"
        try:
            self._entries: dict[str, dict[str, Any]] = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            self._entries = {}
        self._dirty = False

    def get(self, key: str) -> tuple[bool, Any]:
        entry = self._entries.get(key)
        if entry is None or float(entry.get("expires_at", 0)) <= time.time():
            return False, None
        return True, entry.get("value")

    def set(self, key: str, value: Any, ttl: int) -> None:
        self._entries[key] = {"expires_at": int(time.time()) + ttl, "value": value}
        self._dirty = True

    def save(self) -> None:
        if not self._dirty:
            return
        private_directory(self.path.parent)
        with atomic_text_writer(self.path) as stream:
            json.dump(self._entries, stream, separators=(",", ":"))
        self._dirty = False

    def __enter__(self) -> MetadataCache:
        return self

    def __exit__(self, *_args: object) -> None:
        self.save()
