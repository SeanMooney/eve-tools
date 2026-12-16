import io
import json
import os
import unittest
from contextlib import redirect_stdout
from email.message import Message
from email.utils import formatdate
from unittest.mock import patch

from fixtures import TempDir
from local_storage import storage_environment

from teim_eve_tools.cli import _parser, run
from teim_eve_tools.http import EveHTTPError
from teim_eve_tools.market.data import Market


class RefreshTests(unittest.TestCase):
    def test_command_refreshes_only_as_needed_unless_forced(self):
        now = [1000]
        requests = []
        conditional = [False]

        def request(url, headers, **options):
            requests.append((url, dict(headers)))
            response = Message()
            response["ETag"] = '"cached"'
            if conditional[0]:
                raise EveHTTPError(304, response, "unchanged")
            response["Expires"] = formatdate(now[0] + 30, usegmt=True)
            return [], response

        def execute(*flags):
            with redirect_stdout(self.enterContext(io.StringIO())) as output:
                args = _parser().parse_args(["market", "refresh", "--format", "json", *flags])
                self.assertEqual(run(args), 0)
                return json.loads(output.getvalue())["results"]

        def market(db):
            return Market(db, clock=lambda: now[0], request=request)

        with (TempDir() as temporary,
              patch.dict(os.environ, storage_environment(temporary.path)),
              patch("teim_eve_tools.market.refresh.Market", side_effect=market)):
            seeded = execute("--hub", "amarr", "--type-id", "9832")
            self.assertEqual([row["source"] for row in seeded], ["fetched", "fetched"])
            now[0] = 1001
            self.assertEqual(execute("--hub", "jita"), [])
            fresh = execute()
            self.assertEqual([row["source"] for row in fresh], ["cache", "cache"])
            self.assertEqual(len(requests), 2)

            conditional[0] = True
            forced = execute("--force")
            self.assertEqual([row["source"] for row in forced], ["revalidated", "revalidated"])
            self.assertEqual([row["expires"] for row in forced], [1030, 1030])
            self.assertEqual(len(requests), 4)
            self.assertTrue(all(headers["If-None-Match"] == '"cached"' for _, headers in requests[-2:]))
            self.assertEqual({url for url, _ in requests[:2]}, {url for url, _ in requests[-2:]})

            conditional[0] = False
            now[0] = 1030
            due = execute()
            self.assertEqual([row["source"] for row in due], ["fetched", "fetched"])
            self.assertEqual(len(requests), 6)
