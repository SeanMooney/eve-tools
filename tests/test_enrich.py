from __future__ import annotations

import unittest

from teim_eve_tools.enrich import build_summary, enrich_document
from teim_eve_tools.migrations import CURRENT_SCHEMA_VERSION, migrate_document


class FakeResolver:
    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.types = {
            100: {"name": "Rifter", "group_id": 25, "volume": 27289.0, "packaged_volume": 2500.0},
            101: {"name": "200mm AutoCannon I", "group_id": 53, "volume": 5.0},
            102: {"name": "Hobgoblin I", "group_id": 100, "volume": 5.0},
            103: {"name": "Tritanium", "group_id": 18, "volume": 0.01},
            60: {"name": "Asset Safety Wrap", "group_id": 1200, "volume": 1.0},
            105: {"name": "Rifter Blueprint", "group_id": 105, "volume": 0.01},
        }
        self.groups = {
            25: {"name": "Frigate", "category_id": 6},
            53: {"name": "Projectile Weapon", "category_id": 7},
            100: {"name": "Combat Drone", "category_id": 18},
            18: {"name": "Mineral", "category_id": 4},
            1200: {"name": "Asset Safety", "category_id": 2},
            105: {"name": "Frigate Blueprint", "category_id": 9},
        }
        self.categories = {
            2: {"name": "Celestial"}, 4: {"name": "Material"}, 6: {"name": "Ship"},
            7: {"name": "Module"}, 9: {"name": "Blueprint"}, 18: {"name": "Drone"},
        }

    def type(self, value: int): return self.types.get(value)
    def group(self, value: int): return self.groups.get(value)
    def category(self, value: int): return self.categories.get(value)
    def prices(self): return {100: 500_000.0, 103: 5.0, 105: 50_000.0}
    def asset_names(self, _ids): return {1: "My Rifter", 5: "Asset Safety", 9: "Recovered Rifter"}
    def station(self, value: int):
        return {"name": "Jita IV - Moon 4 - Caldari Navy Assembly Plant", "system_id": 30000142} if value == 60003760 else None
    def structure(self, _value: int): return None
    def system(self, value: int):
        return {"name": "Jita", "constellation_id": 20000020, "security_status": 0.9459} if value == 30000142 else None
    def constellation(self, value: int):
        return {"name": "Kimotoro", "region_id": 10000002} if value == 20000020 else None
    def region(self, value: int): return {"name": "The Forge"} if value == 10000002 else None


def asset(item_id: int, type_id: int, location_id: int, location_type: str, flag: str, quantity: int = 1, **extra):
    return {
        "item_id": item_id, "type_id": type_id, "location_id": location_id,
        "location_type": location_type, "location_flag": flag, "quantity": quantity,
        "is_singleton": quantity == 1, **extra,
    }


class EnrichmentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.resolver = FakeResolver()
        self.assets = [
            asset(1, 100, 60003760, "station", "Hangar"),
            asset(2, 101, 1, "item", "HiSlot0"),
            asset(3, 102, 1, "item", "DroneBay", 5),
            asset(4, 103, 1, "item", "Cargo", 100),
            asset(5, 60, 60003760, "station", "AssetSafety"),
            asset(6, 103, 5, "item", "AssetSafety", 25),
            asset(7, 105, 60003760, "station", "Hangar", is_blueprint_copy=True),
            asset(8, 100, 1_012_345_678_901, "other", "Hangar"),
            asset(9, 100, 5, "item", "AssetSafety"),
            asset(10, 101, 9, "item", "HiSlot0"),
            asset(11, 103, 9, "item", "Cargo", 50),
        ]
        self.result = enrich_document({"metadata": {"character_id": 42}, "assets": self.assets}, self.resolver)
        self.rows = {row["item_id"]: row for row in self.result["assets"]}

    def test_station_level_asset(self) -> None:
        row = self.rows[1]
        self.assertEqual(row["root_location_name"], "Jita IV - Moon 4 - Caldari Navy Assembly Plant")
        self.assertEqual(row["region_name"], "The Forge")
        self.assertTrue(row["is_ship"])
        self.assertEqual(row["item_name"], "My Rifter")
        self.assertEqual(row["packaged_volume_m3"], 2500.0)
        self.assertFalse(row["is_in_asset_safety"])
        self.assertIsNone(row["asset_safety_container_id"])

    def test_fitted_module_drone_and_cargo_follow_ship(self) -> None:
        for item_id in (2, 3, 4):
            self.assertEqual(self.rows[item_id]["parent_item_id"], 1)
            self.assertEqual(self.rows[item_id]["container_path"][0]["name"], "My Rifter")
            self.assertEqual(self.rows[item_id]["root_location_id"], 60003760)
        self.assertEqual(self.rows[4]["stack_volume_m3"], 1.0)

    def test_loose_item_inside_asset_safety(self) -> None:
        row = self.rows[6]
        self.assertEqual(row["container_path"][0]["type_name"], "Asset Safety Wrap")
        self.assertEqual(row["root_location_id"], 60003760)
        self.assertEqual(row["root_location_name"], "Jita IV - Moon 4 - Caldari Navy Assembly Plant")
        self.assertEqual(row["solar_system_name"], "Jita")
        self.assertEqual(row["region_name"], "The Forge")
        self.assertEqual(row["security_status"], 0.9459)
        self.assertTrue(row["is_in_asset_safety"])
        self.assertEqual(row["asset_safety_container_id"], 5)

    def test_fitted_ship_inside_asset_safety(self) -> None:
        row = self.rows[9]
        self.assertTrue(row["is_ship"])
        self.assertEqual(row["root_location_id"], 60003760)
        self.assertTrue(row["is_in_asset_safety"])
        self.assertEqual(row["asset_safety_container_id"], 5)

    def test_module_fitted_to_ship_inside_asset_safety(self) -> None:
        row = self.rows[10]
        self.assertEqual([entry["item_id"] for entry in row["container_path"]], [9, 5])
        self.assertEqual(row["root_location_name"], "Jita IV - Moon 4 - Caldari Navy Assembly Plant")
        self.assertTrue(row["is_in_asset_safety"])
        self.assertEqual(row["asset_safety_container_id"], 5)

    def test_cargo_inside_ship_inside_asset_safety(self) -> None:
        row = self.rows[11]
        self.assertEqual([entry["item_id"] for entry in row["container_path"]], [9, 5])
        self.assertEqual(row["solar_system_name"], "Jita")
        self.assertEqual(row["region_name"], "The Forge")
        self.assertTrue(row["is_in_asset_safety"])
        self.assertEqual(row["asset_safety_container_id"], 5)

    def test_blueprint_copy(self) -> None:
        row = self.rows[7]
        self.assertTrue(row["is_blueprint"])
        self.assertTrue(row["is_blueprint_copy"])

    def test_unresolved_structure_is_preserved_and_reported(self) -> None:
        row = self.rows[8]
        self.assertEqual(row["item_id"], 8)
        self.assertIsNone(row["location_name"])
        self.assertIn(1_012_345_678_901, self.result["metadata"]["unresolved_location_ids"])

    def test_summary(self) -> None:
        summary = build_summary(self.result["assets"])
        station = summary["Jita IV - Moon 4 - Caldari Navy Assembly Plant"]
        self.assertEqual(station["total_item_rows"], 10)
        self.assertEqual(station["ship_count"], 2)
        self.assertEqual(station["ship_names_types"][0]["name"], "My Rifter")
        self.assertEqual(station["blueprint_count"], 1)
        self.assertEqual(station["top_20_items_by_estimated_value"][0]["type_name"], "Rifter")


class MigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.resolver = FakeResolver()
        self.raw = {
            "metadata": {"character_id": 42},
            "assets": [
                asset(5, 60, 60003760, "station", "AssetSafety"),
                asset(9, 100, 5, "item", "AssetSafety"),
                asset(10, 101, 9, "item", "HiSlot0"),
            ],
        }

    def test_raw_export_migrates_to_current_schema(self) -> None:
        migrated = migrate_document(self.raw, self.resolver)
        self.assertEqual(migrated["metadata"]["schema_version"], CURRENT_SCHEMA_VERSION)
        self.assertEqual([entry["to_version"] for entry in migrated["metadata"]["migration_history"]], [1, 2])
        module = next(row for row in migrated["assets"] if row["item_id"] == 10)
        self.assertEqual(module["root_location_id"], 60003760)
        self.assertEqual(module["asset_safety_container_id"], 5)
        self.assertNotIn("schema_version", self.raw["metadata"])

    def test_legacy_enriched_export_is_repaired(self) -> None:
        legacy = enrich_document(self.raw, self.resolver)
        for row in legacy["assets"]:
            row.pop("is_in_asset_safety", None)
            row.pop("asset_safety_container_id", None)
            if row["item_id"] == 10:
                row["root_location_name"] = None
        migrated = migrate_document(legacy, self.resolver)
        module = next(row for row in migrated["assets"] if row["item_id"] == 10)
        self.assertEqual(module["root_location_name"], "Jita IV - Moon 4 - Caldari Navy Assembly Plant")
        self.assertTrue(module["is_in_asset_safety"])

    def test_current_schema_migration_is_idempotent(self) -> None:
        first = migrate_document(self.raw, self.resolver)
        second = migrate_document(first, self.resolver)
        self.assertEqual(second, first)


if __name__ == "__main__":
    unittest.main()
