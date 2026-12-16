from __future__ import annotations

import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from teim_eve_tools.cli import _parser, _write_export, run
from teim_eve_tools.config import load_tokens, save_tokens, token_path
from teim_eve_tools.errors import EveToolsError


class ExportTests(unittest.TestCase):
    def test_json_export_contains_metadata_and_assets(self) -> None:
        output = io.StringIO()
        assets = [{"item_id": 1, "type_id": 34, "quantity": 5}]
        _write_export(output, "json", assets, {"item_count": 1})
        self.assertEqual(json.loads(output.getvalue())["assets"], assets)

    def test_csv_export_uses_union_of_fields(self) -> None:
        output = io.StringIO()
        _write_export(output, "csv", [{"item_id": 1}, {"item_id": 2, "quantity": 3}], {})
        self.assertEqual(output.getvalue().splitlines()[0], "item_id,quantity")


class AssetOutputTests(unittest.TestCase):
    def test_asset_migration_rejects_csv_alias_of_input(self):
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / "assets.json"
            original.write_text('{"assets": []}', encoding="utf-8")
            alias = Path(directory) / "alias.csv"
            alias.symlink_to(original)
            args = _parser().parse_args(["assets", "migrate", str(original), "--csv", str(alias)])
            with self.assertRaisesRegex(EveToolsError, "CSV path must differ"):
                run(args)
            self.assertEqual(original.read_text(encoding="utf-8"), '{"assets": []}')

    def test_interrupted_in_place_write_preserves_input(self):
        def fail_during_write(value, stream, **options):
            stream.write('{"assets":')
            raise OSError("test interrupted write")

        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / "assets.json"
            original.write_text('{"assets": []}', encoding="utf-8")
            args = _parser().parse_args(["assets", "migrate", str(original), "--in-place"])
            with (patch("teim_eve_tools.cli.ESIResolver"),
                  patch("teim_eve_tools.cli.migrate_document", return_value={"assets": []}),
                  patch("teim_eve_tools.cli.json.dump", side_effect=fail_during_write)):
                with self.assertRaisesRegex(OSError, "test interrupted write"):
                    run(args)
            self.assertEqual(original.read_text(encoding="utf-8"), '{"assets": []}')
            self.assertEqual(list(Path(directory).iterdir()), [original])


class ConfigTests(unittest.TestCase):
    def test_token_file_is_owner_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"EVE_TOOLS_CONFIG_DIR": directory}
        ):
            save_tokens({"refresh_token": "secret"})
            self.assertEqual(load_tokens()["refresh_token"], "secret")
            self.assertEqual(stat.S_IMODE(token_path().stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()


class MultiCharacterConfigTests(unittest.TestCase):
    def test_legacy_login_is_preserved_and_default_is_independent_of_refresh(self):
        import json
        from unittest.mock import patch

        from teim_eve_tools.auth import valid_access
        from teim_eve_tools.config import list_characters, remove_character, use_character

        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EVE_TOOLS_CONFIG_DIR": directory}):
            main = dict(character_id=1, character_name="Main Pilot", expires_at=0,
                        access_token="old", refresh_token="main-refresh", client_id="app")
            token_path().write_text(json.dumps(main), encoding="utf-8")
            self.assertEqual(load_tokens()["character_id"], 1)
            save_tokens(dict(character_id=2, character_name="Trading Alt", access_token="alt-token"))
            self.assertEqual(load_tokens()["character_id"], 2)
            self.assertEqual(load_tokens("MAIN PILOT")["character_id"], 1)
            with patch("teim_eve_tools.auth._exchange", return_value={"access_token": "new", "expires_in": 900}):
                self.assertEqual(valid_access(1)["access_token"], "new")
            self.assertEqual(load_tokens()["character_id"], 2)
            self.assertEqual([row["character_id"] for row in list_characters()], [1, 2])
            self.assertNotIn("access_token", repr(list_characters()))
            use_character("Main Pilot")
            self.assertEqual(load_tokens()["character_id"], 1)
            self.assertEqual(remove_character("Trading Alt")["character_id"], 2)
            self.assertEqual(load_tokens()["character_id"], 1)


class ClientIDTests(unittest.TestCase):
    def test_login_client_id_precedence_and_dotenv(self):
        from pathlib import Path
        from teim_eve_tools.config import resolve_client_id

        with tempfile.TemporaryDirectory() as directory:
            dotenv = Path(directory) / ".env"
            dotenv.write_text('export EVE_CLIENT_ID="from-file" # local app\nOTHER=$(ignored)\n', encoding="utf-8")
            with patch("teim_eve_tools.config.Path", return_value=dotenv), patch.dict(os.environ, {}, clear=True):
                self.assertEqual(resolve_client_id(None), "from-file")
                with patch.dict(os.environ, {"EVE_CLIENT_ID": "from-env"}):
                    self.assertEqual(resolve_client_id(None), "from-env")
                    self.assertEqual(resolve_client_id("explicit"), "explicit")


class LoginScopeTests(unittest.TestCase):
    def test_trading_alt_requests_only_market_and_wallet_scopes(self):
        from teim_eve_tools.auth import ASSET_SCOPE, TRADING_SCOPE

        self.assertIn("esi-universe.read_structures.v1", ASSET_SCOPE.split())
        self.assertTrue(set(ASSET_SCOPE.split()).isdisjoint(TRADING_SCOPE.split()))
        self.assertEqual(len(TRADING_SCOPE.split()), 4)
