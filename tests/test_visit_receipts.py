from service.domain import visit_receipts

from .domain_support import CONFIRM, FIRST, HOLD, ITEM, REPORT, DatabaseCase


class OutcomeTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.play(0, 1, 2, 3, 6)

    def test_unconfirmed_booking_has_no_outcome(self):
        self.rejected("report-survey", REPORT, "outcome_not_ready", 409)

    def test_retry_creates_one_event(self):
        self.play(8)
        first, repeated = self.play(9, 9)
        self.assertTrue(first["changed"])
        self.assertFalse(repeated["changed"])
        self.assertEqual(first["item_revision"], 1)
        self.assertEqual(first["request_revision"], 1)

    def test_feedback_respects_event_time(self):
        self.play(8, 9)
        params = {"item_id": ITEM, "item_revision": 1}
        prior = self.call("installer-performance", {**params, "as_of": FIRST["as_of"]})
        current = self.call("installer-performance", {**params, "as_of": REPORT["observed_at"]})
        self.assertEqual(prior["samples"], 0)
        self.assertEqual(current["samples"], 1)
        self.assertGreater(current["adjustment"], 0)

    def test_scores_are_scoped_to_supply_revision(self):
        self.play(8, 9)
        self.call("publish-installer", self.item_update())
        at = REPORT["observed_at"]
        with self.app.storage.connection() as db:
            report = visit_receipts.summary(db, {"item_id": ITEM, "item_revision": 2, "as_of": at})
        self.assertEqual(report["adjustment"], 0)
        self.assertEqual(report["samples"], 0)

    def test_distinct_event_id_does_not_double_count(self):
        self.play(8, 9)
        self.rejected("report-survey", {**REPORT, "event_id": "duplicate"}, "outcome_already_recorded", 409)

    def test_feedback_stops_releasing_settled_reservation(self):
        self.play(8, 9)
        self.rejected("cancel-referral", CONFIRM, "commitment_settled", 409)
        self.assertEqual(self.call("referral-receipt", HOLD)["state"], "committed")

    def test_cross_audience_outcome_is_hidden(self):
        self.play(8, 9)
        data = {"event_id": REPORT["event_id"], "audience": "outside"}
        self.rejected("survey-report", data, "unknown_outcome", 404)

    def test_time_decay_attenuates_feedback(self):
        code = REPORT["code"]
        evidence = [{"code": code, "impact": 5, "observed_at": 0}]
        immediate = visit_receipts.score(evidence, 0)
        later = visit_receipts.score(evidence, 86400 * 20)
        self.assertGreater(immediate, later)

    def test_reconcile_shows_unreported_confirmation_until_feedback(self):
        self.play(8)
        query = {"audience": HOLD["audience"], "as_of": REPORT["observed_at"]}
        report, = self.call("reconcile-outcomes", query)["outstanding"]
        self.assertEqual(report["commitment_id"], HOLD["commitment_id"])
        self.assertTrue(report["can_report"])
        self.play(9)
        self.assertEqual(self.call("reconcile-outcomes", query)["outstanding"], [])
