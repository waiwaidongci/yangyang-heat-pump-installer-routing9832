"""Load independent scenario actions into fresh, disposable test databases."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import workflow
from service.errors import ServiceError


FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "demo.json"
STEPS = json.loads(FIXTURE.read_text())
AUDIENCE = STEPS[2]["data"]["audience"]
ITEM = STEPS[0]["data"]["item_id"]
REQUEST = STEPS[2]["data"]["request_id"]
BASIC_REQUEST = {"request_id": REQUEST, "audience": AUDIENCE}
FIRST = STEPS[3]["data"]
HOLD = STEPS[6]["data"]
CONFIRM = STEPS[8]["data"]
REPORT = STEPS[9]["data"]


class DatabaseCase(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        path = Path(self.directory.name) / "operation.sqlite3"
        self.app = Application(path, workflow.configure, workflow.ACTIONS,
                               workflow.REPLAY_ACTIONS)

    def call(self, action, data, request_key=None):
        return self.app.dispatch(action, data, request_key)[0]

    def play(self, *positions):
        return [self.call(STEPS[index]["action"], STEPS[index]["data"]) for index in positions]

    def rejected(self, action, data, code, status):
        with self.assertRaises(ServiceError) as rejected:
            self.call(action, data)
        self.assertEqual(rejected.exception.code, code)
        self.assertEqual(rejected.exception.status, status)

    def item_update(self, **changes):
        return {**STEPS[0]["data"], "revision": 2, **changes}

    def request_update(self, **changes):
        return {**STEPS[2]["data"], "revision": 2, **changes}
