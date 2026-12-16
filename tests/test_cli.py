from __future__ import annotations

import io
import json
import os
import stat
import unittest
from contextlib import redirect_stdout
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import patch

from fixtures import TempDir
from local_storage import storage_environment

from teim_eve_tools.cli import _parser, _write_export, run
from teim_eve_tools.config import load_tokens, save_tokens, token_path
from teim_eve_tools.errors import EveToolsError
from teim_eve_tools.http import EveHTTPError, request_json


class ExportTests(unittest.TestCase):
    def test_json_export_contains_metadata_and_assets(self) -> None:
        output = self.enterContext(io.StringIO())
        assets = [{"item_id": 1, "type_id": 34, "quantity": 5}]
        _write_export(output, "json", assets, {"item_count": 1})
        self.assertEqual(json.loads(output.getvalue())["assets"], assets)

    def test_csv_export_uses_union_of_fields(self) -> None:
        output = self.enterContext(io.StringIO())
        _write_export(output, "csv", [{"item_id": 1}, {"item_id": 2, "quantity": 3}], {})
        self.assertEqual(output.getvalue().splitlines()[0], "item_id,quantity")

    def test_redirected_csv_has_one_line_ending_per_record(self) -> None:
        args = _parser().parse_args(["assets", "export", "--format", "csv"])
        data = io.BytesIO()
        with io.TextIOWrapper(data, encoding="utf-8", newline="\r\n") as stream:
            with (patch("sys.stdout", stream),
                  patch("teim_eve_tools.cli.fetch_assets", return_value=([{"name": "Café"}], {}))):
                self.assertEqual(run(args), 0)
            stream.flush()
            self.assertEqual(data.getvalue(), "name\r\nCafé\r\n".encode())


class AssetOutputTests(unittest.TestCase):
    def test_asset_migration_rejects_csv_alias_of_input(self):
        with TempDir() as temporary:
            directory = Path(temporary.path)
            original = directory / "assets.json"
            original.write_text('{"assets": []}', encoding="utf-8")
            nested = directory / "nested"
            nested.mkdir()
            alias = nested / ".." / original.name
            args = _parser().parse_args(["assets", "migrate", str(original), "--csv", str(alias)])
            with self.assertRaisesRegex(EveToolsError, "CSV path must differ"):
                run(args)
            self.assertEqual(original.read_text(encoding="utf-8"), '{"assets": []}')

    def test_interrupted_in_place_write_preserves_input(self):
        failed_stream = None
        unlink = Path.unlink

        def fail_during_write(value, stream, **options):
            nonlocal failed_stream
            failed_stream = stream
            stream.write('{"assets":')
            raise OSError("test interrupted write")

        def unlink_closed_temp(path, *, missing_ok=False):
            if failed_stream is not None and path == Path(failed_stream.name):
                self.assertTrue(failed_stream.closed, "Close the temporary file before removing it")
            return unlink(path, missing_ok=missing_ok)

        with TempDir() as temporary:
            directory = temporary.path
            original = Path(directory) / "assets.json"
            original.write_text('{"assets": []}', encoding="utf-8")
            args = _parser().parse_args(["assets", "migrate", str(original), "--in-place"])
            with (patch("teim_eve_tools.cli.ESIResolver"),
                  patch("teim_eve_tools.cli.migrate_document", return_value={"assets": []}),
                  patch("teim_eve_tools.cli.json.dump", side_effect=fail_during_write),
                  patch.object(Path, "unlink", autospec=True, side_effect=unlink_closed_temp)):
                with self.assertRaisesRegex(OSError, "test interrupted write"):
                    run(args)
            self.assertEqual(original.read_text(encoding="utf-8"), '{"assets": []}')
            self.assertEqual(list(Path(directory).iterdir()), [original])


class ConfigTests(unittest.TestCase):
    def test_token_file_is_owner_only(self) -> None:
        with TempDir() as temporary, patch.dict(
            os.environ, storage_environment(temporary.path)
        ):
            save_tokens({"refresh_token": "secret"})
            self.assertEqual(load_tokens()["refresh_token"], "secret")
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(token_path().stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()


class MultiCharacterConfigTests(unittest.TestCase):
    def test_legacy_login_is_preserved_and_default_is_independent_of_refresh(self):
        import json
        from unittest.mock import patch

        from teim_eve_tools.auth import valid_access
        from teim_eve_tools.config import list_characters, remove_character, use_character

        with TempDir() as temporary, patch.dict(os.environ, storage_environment(temporary.path)):
            main = dict(character_id=1, character_name="Main Pilot", expires_at=0,
                        access_token="old", refresh_token="main-refresh", client_id="app")
            token_path().parent.mkdir(mode=0o700, parents=True)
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

        with TempDir() as temporary:
            dotenv = Path(temporary.path) / ".env"
            dotenv.write_text('export EVE_CLIENT_ID="from-file" # local app\nOTHER=$(ignored)\n', encoding="utf-8")
            with patch("teim_eve_tools.config.Path", return_value=dotenv), patch.dict(os.environ, {}, clear=True):
                self.assertEqual(resolve_client_id(None), "from-file")
                with patch.dict(os.environ, {"EVE_CLIENT_ID": "from-env"}):
                    self.assertEqual(resolve_client_id(None), "from-env")
                    self.assertEqual(resolve_client_id("explicit"), "explicit")


class LoginTests(unittest.TestCase):
    def test_trading_alt_requests_only_market_and_wallet_scopes(self):
        from teim_eve_tools.auth import ASSET_SCOPE, TRADING_SCOPE

        self.assertIn("esi-universe.read_structures.v1", ASSET_SCOPE.split())
        self.assertTrue(set(ASSET_SCOPE.split()).isdisjoint(TRADING_SCOPE.split()))
        self.assertEqual(len(TRADING_SCOPE.split()), 4)

    def test_browser_failure_closes_callback_listener(self):
        from teim_eve_tools.auth import login

        with (patch("teim_eve_tools.auth.ThreadingHTTPServer", autospec=True) as server_class,
              patch("teim_eve_tools.auth.webbrowser.open", side_effect=OSError("browser failed")),
              redirect_stdout(self.enterContext(io.StringIO()))):
            server = server_class.return_value
            server.server_close.return_value = None
            server.__exit__.side_effect = lambda *exc: server.server_close()
            with self.assertRaisesRegex(OSError, "browser failed"):
                login("test-client")
            server.server_close.assert_called_once_with()
            server.shutdown.assert_not_called()


class HTTPTests(unittest.TestCase):
    def test_http_error_closes_response(self):
        url = "https://example.invalid/"
        headers = Message()
        body = self.enterContext(io.BytesIO(b'{"error":"unavailable"}'))
        response = HTTPError(url, 503, "Service Unavailable", headers, body)
        with patch("teim_eve_tools.http.urlopen", side_effect=response):
            with self.assertRaisesRegex(EveHTTPError, "HTTP 503 from EVE: unavailable"):
                request_json(url)
        self.assertTrue(body.closed)
