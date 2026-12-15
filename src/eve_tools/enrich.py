from __future__ import annotations

import csv
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlencode

from .assets import COMPATIBILITY_DATE, ESI_ROOT
from .auth import valid_access
from .cache import MetadataCache
from .errors import EveToolsError
from .output import atomic_text_writer
from .http import request_json

STATIC_TTL = 30 * 24 * 60 * 60
DYNAMIC_TTL = 24 * 60 * 60
FAILED_TTL = 60 * 60
CSV_FIELDS = [
    "item_id", "type_id", "type_name", "group_name", "category_name", "quantity",
    "volume_m3", "stack_volume_m3", "location_flag", "parent_item_id",
    "root_location_id", "root_location_name", "is_in_asset_safety",
    "asset_safety_container_id", "solar_system_id", "solar_system_name",
    "region_name", "security_status",
    "is_ship", "is_blueprint", "is_blueprint_copy", "estimated_unit_price",
    "estimated_stack_value",
]
LOCATION_FIELDS = [
    "location_name", "solar_system_id", "solar_system_name", "constellation_id",
    "constellation_name", "region_id", "region_name", "security_status",
]


class ESIResolver:
    """Deduplicated, persistent metadata lookups against read-only ESI routes."""

    def __init__(self, cache: MetadataCache | None = None, *, character: str | int | None = None) -> None:
        self.cache = cache or MetadataCache()
        self.character = character
        self.warnings: list[str] = []
        self._tokens: dict[str, Any] | None = None

    @property
    def headers(self) -> dict[str, str]:
        return {"X-Compatibility-Date": COMPATIBILITY_DATE}

    def _get(self, key: str, path: str, *, authenticated: bool = False, ttl: int = STATIC_TTL) -> Any:
        headers = self.headers
        if authenticated:
            try:
                self._tokens = self._tokens or valid_access(self.character)
                key = f"character:{self._tokens['character_id']}:{key}"
                headers = {**headers, "Authorization": f"Bearer {self._tokens['access_token']}"}
            except (EveToolsError, KeyError) as exc:
                self.warnings.append(f"{key}: {exc}")
                return None
        found, value = self.cache.get(key)
        if found:
            return value
        try:
            value, _ = request_json(f"{ESI_ROOT}{path}", headers=headers)
            self.cache.set(key, value, ttl)
            return value
        except EveToolsError as exc:
            self.warnings.append(f"{key}: {exc}")
            self.cache.set(key, None, FAILED_TTL)
            return None

    def type(self, type_id: int) -> dict[str, Any] | None:
        return self._get(f"type:{type_id}", f"/universe/types/{type_id}/")

    def group(self, group_id: int) -> dict[str, Any] | None:
        return self._get(f"group:{group_id}", f"/universe/groups/{group_id}/")

    def category(self, category_id: int) -> dict[str, Any] | None:
        return self._get(f"category:{category_id}", f"/universe/categories/{category_id}/")

    def station(self, station_id: int) -> dict[str, Any] | None:
        return self._get(f"station:{station_id}", f"/universe/stations/{station_id}/")

    def structure(self, structure_id: int) -> dict[str, Any] | None:
        return self._get(
            f"structure:{structure_id}", f"/universe/structures/{structure_id}/",
            authenticated=True, ttl=DYNAMIC_TTL,
        )

    def system(self, system_id: int) -> dict[str, Any] | None:
        return self._get(f"system:{system_id}", f"/universe/systems/{system_id}/")

    def constellation(self, constellation_id: int) -> dict[str, Any] | None:
        return self._get(
            f"constellation:{constellation_id}",
            f"/universe/constellations/{constellation_id}/",
        )

    def region(self, region_id: int) -> dict[str, Any] | None:
        return self._get(f"region:{region_id}", f"/universe/regions/{region_id}/")

    def prices(self) -> dict[int, float]:
        records = self._get("market-prices", "/markets/prices/", ttl=DYNAMIC_TTL) or []
        return {
            int(record["type_id"]): float(record["average_price"])
            for record in records
            if record.get("average_price") is not None
        }

    def asset_names(self, item_ids: Iterable[int]) -> dict[int, str]:
        unique_ids = sorted(set(item_ids))
        if not unique_ids:
            return {}
        try:
            self._tokens = self._tokens or valid_access(self.character)
        except EveToolsError as exc:
            self.warnings.append(f"asset names: {exc}")
            return {}
        character_id = int(self._tokens["character_id"])
        result: dict[int, str] = {}
        missing: list[int] = []
        for item_id in unique_ids:
            found, value = self.cache.get(f"character:{character_id}:asset-name:{item_id}")
            if found:
                if value:
                    result[item_id] = str(value)
            else:
                missing.append(item_id)
        for offset in range(0, len(missing), 1000):
            batch = missing[offset:offset + 1000]
            headers = {
                **self.headers,
                "Authorization": f"Bearer {self._tokens['access_token']}",
                "Content-Type": "application/json",
            }
            try:
                records, _ = request_json(
                    f"{ESI_ROOT}/characters/{character_id}/assets/names/",
                    method="POST", headers=headers,
                    data=("[" + ",".join(str(value) for value in batch) + "]").encode("ascii"),
                )
                names = {int(record["item_id"]): str(record["name"]) for record in records}
                for item_id in batch:
                    value = names.get(item_id)
                    self.cache.set(f"character:{character_id}:asset-name:{item_id}", value, DYNAMIC_TTL)
                    if value:
                        result[item_id] = value
            except EveToolsError as exc:
                self.warnings.append(f"asset names batch: {exc}")
        return result

    def close(self) -> None:
        self.cache.save()


def _type_metadata(type_id: int, resolver: ESIResolver) -> dict[str, Any] | None:
    record = resolver.type(type_id)
    if not record:
        return None
    group_id = record.get("group_id")
    group = resolver.group(int(group_id)) if group_id is not None else None
    category_id = group.get("category_id") if group else None
    category = resolver.category(int(category_id)) if category_id is not None else None
    category_name = category.get("name") if category else None
    return {
        "type_name": record.get("name"),
        "group_id": group_id,
        "group_name": group.get("name") if group else None,
        "category_id": category_id,
        "category_name": category_name,
        "volume_m3": record.get("volume"),
        "packaged_volume_m3": record.get("packaged_volume"),
        "is_ship": category_name == "Ship",
        "ship_group": group.get("name") if group and category_name == "Ship" else None,
        "is_blueprint": category_name == "Blueprint",
    }


def _location_metadata(location_id: int, location_type: str, resolver: ESIResolver) -> dict[str, Any]:
    result = {field: None for field in LOCATION_FIELDS}
    system_id: int | None = None
    if location_type == "station" or 60_000_000 <= location_id < 70_000_000:
        station = resolver.station(location_id)
        if station:
            result["location_name"] = station.get("name")
            system_id = station.get("system_id")
    elif location_type == "solar_system" or 30_000_000 <= location_id < 32_000_000:
        system_id = location_id
    elif location_id >= 1_000_000_000_000:
        structure = resolver.structure(location_id)
        if structure:
            result["location_name"] = structure.get("name")
            system_id = structure.get("solar_system_id")
    if system_id is not None:
        result["solar_system_id"] = int(system_id)
        system = resolver.system(int(system_id))
        if system:
            result["solar_system_name"] = system.get("name")
            result["security_status"] = system.get("security_status")
            constellation_id = system.get("constellation_id")
            result["constellation_id"] = constellation_id
            if constellation_id is not None:
                constellation = resolver.constellation(int(constellation_id))
                if constellation:
                    result["constellation_name"] = constellation.get("name")
                    region_id = constellation.get("region_id")
                    result["region_id"] = region_id
                    if region_id is not None:
                        region = resolver.region(int(region_id))
                        if region:
                            result["region_name"] = region.get("name")
        if result["location_name"] is None:
            result["location_name"] = result["solar_system_name"]
    return result


def enrich_document(document: dict[str, Any], resolver: ESIResolver) -> dict[str, Any]:
    original_assets = document.get("assets")
    if not isinstance(original_assets, list):
        raise EveToolsError("Input JSON must contain a top-level `assets` array.")
    assets_by_id = {
        int(asset["item_id"]): asset for asset in original_assets
        if isinstance(asset, dict) and "item_id" in asset
    }
    named_item_ids = {
        int(asset["location_id"]) for asset in original_assets
        if asset.get("location_type") == "item" and isinstance(asset.get("location_id"), int)
    }
    named_item_ids.update(
        int(asset["item_id"]) for asset in original_assets
        if asset.get("is_singleton") and isinstance(asset.get("item_id"), int)
    )
    names = resolver.asset_names(named_item_ids)
    prices = resolver.prices()
    type_cache: dict[int, dict[str, Any] | None] = {}
    location_cache: dict[tuple[int, str], dict[str, Any]] = {}
    unresolved_types: set[int] = set()
    unresolved_locations: set[int] = set()
    enriched_assets: list[dict[str, Any]] = []

    def cached_type(type_id: int) -> dict[str, Any] | None:
        if type_id not in type_cache:
            type_cache[type_id] = _type_metadata(type_id, resolver)
        return type_cache[type_id]

    def is_asset_safety_container(asset: dict[str, Any]) -> bool:
        return asset.get("location_flag") == "AssetSafety" and int(asset.get("type_id", 0)) == 60

    for original in original_assets:
        asset = dict(original)
        type_id = int(asset["type_id"])
        type_data = cached_type(type_id)
        if type_data is None:
            unresolved_types.add(type_id)
            type_data = {
                "type_name": None, "group_id": None, "group_name": None,
                "category_id": None, "category_name": None, "volume_m3": None,
                "packaged_volume_m3": None, "is_ship": None, "ship_group": None,
                "is_blueprint": None,
            }
        asset.update(type_data)
        asset["item_name"] = names.get(int(original["item_id"]))
        asset["is_blueprint_copy"] = original.get("is_blueprint_copy")
        quantity = original.get("quantity")
        volume = asset.get("volume_m3")
        asset["stack_volume_m3"] = (
            float(volume) * int(quantity) if volume is not None and quantity is not None else None
        )
        unit_price = prices.get(type_id)
        asset["estimated_unit_price"] = unit_price
        asset["estimated_stack_value"] = (
            unit_price * int(quantity) if unit_price is not None and quantity is not None else None
        )
        asset["price_source"] = "ESI average_price" if unit_price is not None else None

        parent_item_id = int(original["location_id"]) if original.get("location_type") == "item" else None
        asset["parent_item_id"] = parent_item_id
        path: list[dict[str, Any]] = []
        seen = {int(original["item_id"])}
        cursor = original
        asset_safety = original if is_asset_safety_container(original) else None
        while cursor.get("location_type") == "item":
            parent_id = int(cursor["location_id"])
            if parent_id in seen:
                resolver.warnings.append(f"asset parent cycle at item {parent_id}")
                break
            seen.add(parent_id)
            parent = assets_by_id.get(parent_id)
            parent_type = cached_type(int(parent["type_id"])) if parent else None
            path.append({
                "item_id": parent_id,
                "name": names.get(parent_id),
                "type_name": parent_type.get("type_name") if parent_type else None,
            })
            if parent is None:
                break
            cursor = parent
            if is_asset_safety_container(cursor):
                asset_safety = cursor
        asset["container_path"] = path
        if asset_safety is not None:
            # An Asset Safety wrapper is an item, but its own location points at
            # the physical NPC station where the package can be recovered.
            root_id = int(asset_safety["location_id"])
            root_type = str(asset_safety.get("location_type", "station"))
            asset["is_in_asset_safety"] = True
            asset["asset_safety_container_id"] = int(asset_safety["item_id"])
        else:
            root_id = int(cursor["location_id"])
            root_type = str(cursor.get("location_type", "other"))
            asset["is_in_asset_safety"] = False
            asset["asset_safety_container_id"] = None
        asset["root_location_id"] = root_id
        location_key = (root_id, root_type)
        if location_key not in location_cache:
            location_cache[location_key] = _location_metadata(root_id, root_type, resolver)
        location = location_cache[location_key]
        asset.update(location)
        asset["root_location_name"] = location.get("location_name")
        if location.get("location_name") is None:
            unresolved_locations.add(root_id)
        enriched_assets.append(asset)

    metadata = dict(document.get("metadata") or {})
    metadata.update({
        "enriched": True,
        "enriched_at": datetime.now(timezone.utc).isoformat(),
        "type_lookup_source": "EVE ESI universe types/groups/categories",
        "price_source": "EVE ESI average_price",
        "unresolved_type_ids": sorted(unresolved_types),
        "unresolved_location_ids": sorted(unresolved_locations),
        "lookup_warnings": list(dict.fromkeys(resolver.warnings)),
    })
    return {"metadata": metadata, "assets": enriched_assets}


def build_summary(assets: list[dict[str, Any]]) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for asset in assets:
        grouped[str(asset.get("root_location_name") or "Unresolved")].append(asset)
    result: dict[str, Any] = {}
    for name, rows in sorted(grouped.items()):
        ships = [row for row in rows if row.get("is_ship")]
        blueprints = [row for row in rows if row.get("is_blueprint")]
        valued = [row for row in rows if row.get("estimated_stack_value") is not None]
        result[name] = {
            "total_item_rows": len(rows),
            "total_stack_volume_m3": sum(float(row.get("stack_volume_m3") or 0) for row in rows),
            "total_estimated_value": sum(float(row.get("estimated_stack_value") or 0) for row in rows),
            "ship_count": len(ships),
            "ship_names_types": [
                {"item_id": row.get("item_id"), "name": row.get("item_name"),
                 "type_name": row.get("type_name"), "group": row.get("ship_group")}
                for row in ships
            ],
            "blueprint_count": len(blueprints),
            "top_20_items_by_estimated_value": [
                {"item_id": row.get("item_id"), "type_name": row.get("type_name"),
                 "estimated_stack_value": row.get("estimated_stack_value")}
                for row in sorted(valued, key=lambda value: float(value["estimated_stack_value"]), reverse=True)[:20]
            ],
        }
    return result


def write_csv(path: Path, assets: list[dict[str, Any]]) -> None:
    with atomic_text_writer(path) as stream:
        writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(assets)
