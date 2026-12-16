from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from .enrich import ESIResolver, enrich_document
from .errors import EveToolsError

CURRENT_SCHEMA_VERSION = 2
MigrationFunction = Callable[[dict[str, Any], ESIResolver], dict[str, Any]]


@dataclass(frozen=True)
class Migration:
    from_version: int
    to_version: int
    name: str
    apply: MigrationFunction


_MIGRATIONS: dict[int, Migration] = {}


def register(from_version: int, to_version: int, name: str):
    """Register one forward-only export migration."""
    if to_version != from_version + 1:
        raise ValueError("Migrations must advance exactly one schema version")

    def decorator(function: MigrationFunction) -> MigrationFunction:
        if from_version in _MIGRATIONS:
            raise ValueError(f"Duplicate migration from schema {from_version}")
        _MIGRATIONS[from_version] = Migration(from_version, to_version, name, function)
        return function

    return decorator


def detect_schema_version(document: dict[str, Any]) -> int:
    """Recognize historical exports which predate explicit schema versions."""
    metadata = document.get("metadata") or {}
    explicit = metadata.get("schema_version")
    if explicit is not None:
        try:
            return int(explicit)
        except (TypeError, ValueError) as exc:
            raise EveToolsError(f"Invalid export schema_version: {explicit!r}") from exc
    return 1 if metadata.get("enriched") is True else 0


@register(0, 1, "enrich raw asset export")
def _raw_to_enriched(document: dict[str, Any], resolver: ESIResolver) -> dict[str, Any]:
    return enrich_document(document, resolver)


@register(1, 2, "repair Asset Safety physical roots")
def _repair_asset_safety(document: dict[str, Any], resolver: ESIResolver) -> dict[str, Any]:
    assets = document.get("assets") or []
    # A freshly enriched document already contains the schema-2 fields. Legacy
    # enriched exports do not, so refresh those through the canonical enricher.
    if all(
        isinstance(asset, dict)
        and "is_in_asset_safety" in asset
        and "asset_safety_container_id" in asset
        for asset in assets
    ):
        return document
    return enrich_document(document, resolver)


def migrate_document(
    document: dict[str, Any],
    resolver: ESIResolver,
    *,
    target_version: int = CURRENT_SCHEMA_VERSION,
) -> dict[str, Any]:
    """Return a copy upgraded through every required schema migration."""
    if not isinstance(document, dict):
        raise EveToolsError("Asset export must be a JSON object.")
    version = detect_schema_version(document)
    if version > CURRENT_SCHEMA_VERSION:
        raise EveToolsError(
            f"Export schema {version} is newer than this tool supports ({CURRENT_SCHEMA_VERSION})."
        )
    if target_version < version or target_version > CURRENT_SCHEMA_VERSION:
        raise EveToolsError(f"Cannot migrate schema {version} to {target_version}.")
    migrated = deepcopy(document)
    metadata = migrated.setdefault("metadata", {})
    history = list(metadata.get("migration_history") or [])
    while version < target_version:
        migration = _MIGRATIONS.get(version)
        if migration is None:
            raise EveToolsError(f"No migration is registered for export schema {version}.")
        migrated = migration.apply(migrated, resolver)
        metadata = migrated.setdefault("metadata", {})
        version = migration.to_version
        metadata["schema_version"] = version
        history.append({
            "from_version": migration.from_version,
            "to_version": migration.to_version,
            "name": migration.name,
            "migrated_at": datetime.now(timezone.utc).isoformat(),
        })
        metadata["migration_history"] = history
    metadata["schema_version"] = version
    return migrated
