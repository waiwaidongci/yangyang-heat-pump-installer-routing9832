from service.domain import installer_roster

from .domain_support import ITEM, DatabaseCase, STEPS


class SupplyTests(DatabaseCase):
    def test_initial_snapshot_and_replay(self):
        initial, replay = self.play(0, 0)
        self.assertTrue(initial["changed"])
        self.assertFalse(replay["changed"])
        self.assertEqual(initial["revision"], replay["revision"])
        current = self.call("inspect-supply", {"item_id": ITEM})
        self.assertEqual(current["spec"], initial["spec"])

    def test_bad_version_never_overwrites(self):
        self.play(0)
        self.rejected("publish-installer", self.item_update(revision=3), "supply_version_conflict", 409)
        history = self.call("installer-history", {"item_id": ITEM})
        self.assertEqual([row["revision"] for row in history["versions"]], [1])

    def test_reviewed_takedown_has_previous_version(self):
        self.play(0)
        status = self.call("set-installer-status", {"item_id": ITEM, "expected_revision": 1, "status": "suspended"})
        self.assertEqual(status["status"], "suspended")
        history = self.call("installer-history", {"item_id": ITEM})
        self.assertEqual([row["status"] for row in history["versions"]], ["suspended", "available"])

    def test_bad_market_requires_new_identifier(self):
        self.play(0)
        self.rejected("publish-installer", self.item_update(market="other"), "market_conflict", 409)
        self.assertEqual(self.call("inspect-supply", {"item_id": ITEM})["market"], STEPS[0]["data"]["market"])

    def test_bool_is_not_a_capacity(self):
        corrupted = {**STEPS[0]["data"], "capacity": True}
        self.rejected("publish-installer", corrupted, "invalid_action_input", 422)
        self.rejected("inspect-supply", {"item_id": ITEM}, "unknown_supply", 404)

    def test_live_coverage_ignores_retired_versions(self):
        self.play(0, 1)
        self.call("set-installer-status", {"item_id": ITEM, "expected_revision": 1, "status": "retired"})
        market = STEPS[0]["data"]["market"]
        result = self.call("supply-coverage", {"market": market})
        self.assertEqual(result["states"], {"available": 1, "suspended": 0, "retired": 1})
        self.assertEqual(result["capacity"], 2)

    def test_capacity_cannot_undercut_confirmed_fulfillment(self):
        self.play(0, 1, 2, 3, 6, 8)
        self.rejected("publish-installer", self.item_update(capacity=0), "capacity_conflict", 409)
        with self.app.storage.connection() as db:
            self.assertEqual(installer_roster.get(db, ITEM)["capacity"], 2)

    def test_retired_supply_cannot_be_restored(self):
        self.play(0)
        self.call("set-installer-status", {"item_id": ITEM, "expected_revision": 1, "status": "retired"})
        self.rejected("publish-installer", self.item_update(revision=3), "retired_supply", 409)
