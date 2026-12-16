import os
import sqlite3
import subprocess
import sys
import time
import unittest
from email.message import Message
from email.utils import formatdate
from pathlib import Path
from unittest.mock import patch

from fixtures import TempDir
from local_storage import storage_environment

from teim_eve_tools.config import load_tokens, save_tokens
from teim_eve_tools.market.data import Market, database
from teim_eve_tools.paths import cache_dir, config_dir, state_dir


REFRESH = """
import sys
import time
from pathlib import Path

from teim_eve_tools.config import refresh_tokens

root, worker = Path(sys.argv[1]), sys.argv[2]

def exchange(tokens):
    with (root / "exchanges").open("a", encoding="utf-8") as calls:
        calls.write(worker + "\\n")
    (root / "refreshing").touch()
    deadline = time.monotonic() + 15
    while not (root / "release").exists():
        if time.monotonic() >= deadline:
            raise RuntimeError("Timed out waiting for the test to release refresh")
        time.sleep(0.01)
    tokens.update(access_token="new", expires_at=100)

(root / (worker + "-started")).touch()
assert refresh_tokens(1, exchange, expires_before=10)["access_token"] == "new"
"""

HOLD_LOCK = """
import sys
import time
from pathlib import Path
from fasteners import InterProcessLock
from teim_eve_tools.paths import state_dir

with InterProcessLock(state_dir() / "tokens.lock"):
    Path(sys.argv[1]).touch()
    time.sleep(60)
"""

REFRESH_MARKET = """
import sys
import time
from email.message import Message
from email.utils import formatdate
from pathlib import Path

from teim_eve_tools.market.data import Market, database
from teim_eve_tools.paths import cache_dir

root = Path(sys.argv[1])

def request(url, **options):
    (root / "fetching").touch()
    deadline = time.monotonic() + 15
    while not (root / "release").exists():
        if time.monotonic() >= deadline:
            raise RuntimeError("Timed out waiting for the test to release refresh")
        time.sleep(0.01)
    headers = Message()
    headers["Expires"] = formatdate(time.time() + 600, usegmt=True)
    return [{"price": "120"}], headers

with database(cache_dir(), "esi.sqlite3") as db:
    Market(db, request=request).get("/test/", force=True)
"""


class DirectoryTests(unittest.TestCase):
    def test_native_paths(self):
        with TempDir() as temporary:
            home = Path(temporary.path)
            settings = dict(APPDATA=str(home / "Roaming"), LOCALAPPDATA=str(home / "Local"),
                            XDG_CONFIG_HOME="relative", XDG_CACHE_HOME="", XDG_STATE_HOME=str(home / "state"))
            cases = {
                "linux": (home / ".config/eve-tools", home / "state/eve-tools", home / ".cache/eve-tools"),
                "darwin": (home / "Library/Application Support/eve-tools",) * 2 + (home / "Library/Caches/eve-tools",),
                "win32": (home / "Roaming/eve-tools", home / "Local/eve-tools/State", home / "Local/eve-tools/Cache"),
            }
            for platform, expected in cases.items():
                with (self.subTest(platform=platform), patch.dict(os.environ, settings, clear=True),
                      patch("teim_eve_tools.paths.sys.platform", platform),
                      patch("teim_eve_tools.paths.Path.home", return_value=home)):
                    self.assertEqual((config_dir(), state_dir(), cache_dir()), expected)


class DatabaseTests(unittest.TestCase):
    def test_database_closes_connection_when_initialization_fails(self):
        temporary = self.enterContext(TempDir())
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        connection.set_authorizer(lambda *args: sqlite3.SQLITE_DENY)
        with patch("teim_eve_tools.market.data.sqlite3.connect", return_value=connection):
            with self.assertRaises(sqlite3.DatabaseError):
                with database(Path(temporary.path), "failed.sqlite3"):
                    self.fail("Database setup unexpectedly succeeded")
        with self.assertRaises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")


class StorageProcessTests(unittest.TestCase):
    def start_worker(self, code, env, *arguments):
        process = subprocess.Popen([sys.executable, "-c", code, *map(str, arguments)], env=env)

        def cleanup():
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)

        self.addCleanup(cleanup)
        return process

    def wait_for_file(self, path, process):
        deadline = time.monotonic() + 10
        while not path.exists():
            self.assertIsNone(process.poll(), f"Worker exited before creating {path.name}")
            self.assertLess(time.monotonic(), deadline, f"Worker did not create {path.name}")
            time.sleep(0.01)

    def setUp(self):
        temporary = self.enterContext(TempDir())
        self.root = Path(temporary.path)
        self.enterContext(patch.dict(os.environ, storage_environment(temporary.path)))
        self.env = os.environ.copy()

    def test_two_processes_exchange_the_expired_token_once(self):
        save_tokens(dict(character_id=1, access_token="old", expires_at=0))
        first = self.start_worker(REFRESH, self.env, self.root, "first")
        self.wait_for_file(self.root / "refreshing", first)
        second = self.start_worker(REFRESH, self.env, self.root, "second")
        self.wait_for_file(self.root / "second-started", second)
        with self.assertRaises(subprocess.TimeoutExpired):
            second.wait(timeout=0.2)
        (self.root / "release").touch()
        self.assertEqual(first.wait(timeout=10), 0)
        self.assertEqual(second.wait(timeout=10), 0)
        self.assertEqual((self.root / "exchanges").read_text(encoding="utf-8"), "first\n")

    def test_stopped_process_releases_token_lock(self):
        save_tokens(dict(character_id=1, access_token="old", expires_at=0))
        ready = self.root / "locked"
        holder = self.start_worker(HOLD_LOCK, self.env, ready)
        self.wait_for_file(ready, holder)
        holder.kill()
        holder.wait(timeout=10)
        self.assertEqual(load_tokens(1)["access_token"], "old")

    def test_market_reader_can_use_cached_data_during_refresh(self):
        def initial_response(url, **options):
            headers = Message()
            headers["Expires"] = formatdate(time.time() + 600, usegmt=True)
            return [{"price": "100"}], headers

        with database(cache_dir(), "esi.sqlite3") as db:
            initial = Market(db, request=initial_response).get("/test/")
            reader = Market(db, offline=True)
            writer = self.start_worker(REFRESH_MARKET, self.env, self.root)
            self.wait_for_file(self.root / "fetching", writer)
            self.assertEqual(reader.get("/test/"), initial)
            (self.root / "release").touch()
            self.assertEqual(writer.wait(timeout=10), 0)
            self.assertEqual(reader.get("/test/"), [{"price": "120"}])
