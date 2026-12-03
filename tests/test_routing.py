from service.domain import routing

from .domain_support import BASIC_REQUEST, FIRST, ITEM, DatabaseCase, STEPS


class RankingTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.play(0, 1, 2)

    def test_eligibility_precedes_scoring(self):
        result = self.play(3)[0]
        self.assertEqual(result["item_ids"], [ITEM])
        self.assertEqual(result["exclusions"], {"outdated_capacity": 1})
        included, = result["candidates"]
        self.assertEqual(included["score"], sum(included["components"].values()))
        self.assertEqual(included["components"]["operating_history"], 0)

    def test_supply_versions_are_copied_to_decision(self):
        old = self.play(3)[0]
        self.call("publish-installer", self.item_update())
        new = self.call("route-referral", {**FIRST, "decision_id": "decision-new"})
        self.assertEqual(old["candidates"][0]["item_revision"], 1)
        self.assertEqual(new["candidates"][0]["item_revision"], 2)
        self.assertEqual(new["request_revision"], old["request_revision"])

    def test_historical_decision_is_unchanged_after_outage(self):
        old = self.play(3)[0]
        self.call("set-installer-status", {"item_id": ITEM, "expected_revision": 1, "status": "suspended"})
        stored = self.call("referral-shortlist", {**BASIC_REQUEST, "decision_id": FIRST["decision_id"]})
        self.assertEqual(stored, old)
        with self.app.storage.connection() as db:
            difference = routing.decision_drift(
                db, {**BASIC_REQUEST, "decision_id": FIRST["decision_id"], "as_of": FIRST["as_of"]}
            )
        self.assertEqual(difference["stale_items"], [ITEM])

    def test_request_revision_is_checked(self):
        self.call("publish-lead", self.request_update())
        self.rejected("route-referral", {**FIRST, "request_revision": 1}, "stale_request", 409)

    def test_reused_decision_identifier_cannot_change_query(self):
        self.play(3)
        self.rejected("route-referral", {**FIRST, "limit": 2}, "decision_conflict", 409)

    def test_supply_preview_emits_domain_specific_evidence(self):
        result = self.play(4)[0]
        for key, value in STEPS[4]["expect"].items():
            self.assertEqual(result[key], value)

    def test_capacity_is_visible_after_hold(self):
        self.play(3, 6)
        available = self.call("route-referral", {**FIRST, "decision_id": "after-hold"})
        self.assertEqual(available["candidates"][0]["remaining"], 1)

    def test_zero_eligible_has_machine_readable_reason(self):
        self.call("set-installer-status", {"item_id": ITEM, "expected_revision": 1, "status": "suspended"})
        data = {**BASIC_REQUEST, "as_of": FIRST["as_of"]}
        summary = self.call("eligibility-summary", data)
        self.assertIsNone(summary["leading_score"])
        self.assertEqual(summary["eligible"], 0)
        self.assertEqual(summary["exclusions"], {"outdated_capacity": 1, "suspended": 1})
