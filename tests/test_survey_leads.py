from service.domain import survey_leads

from .domain_support import AUDIENCE, BASIC_REQUEST, DatabaseCase, STEPS


class RequestTests(DatabaseCase):
    def test_first_request_replay_is_idempotent(self):
        old, new = self.play(2, 2)
        self.assertEqual(new["valid_from"], old["valid_from"])
        self.assertFalse(new["changed"])
        self.assertEqual(self.call("survey-lead", BASIC_REQUEST)["revision"], 1)

    def test_cross_audience_read_does_not_leak(self):
        self.play(2)
        other = {**BASIC_REQUEST, "audience": "outside"}
        self.rejected("survey-lead", other, "unknown_request", 404)
        self.rejected("publish-lead", self.request_update(audience="outside"), "unknown_request", 404)

    def test_exact_expiration_is_not_live(self):
        self.play(2)
        fact = self.call("survey-lead", BASIC_REQUEST)
        with self.assertRaisesRegex(Exception, "outside"):
            survey_leads.require_live(fact, fact["valid_until"])
        matches = self.call("open-requests", {"audience": AUDIENCE, "as_of": fact["valid_until"]})
        self.assertFalse(matches["open_requests"])

    def test_pause_removes_request_from_live_queue(self):
        self.play(2)
        query = {"audience": AUDIENCE, "as_of": STEPS[3]["data"]["as_of"]}
        self.assertEqual(len(self.call("open-requests", query)["open_requests"]), 1)
        self.call("publish-lead", self.request_update(status="paused"))
        self.assertEqual(self.call("open-requests", query)["open_requests"], [])

    def test_history_retains_prior_conditions(self):
        self.play(2)
        self.call("publish-lead", self.request_update(units=2))
        diff = self.call("request-changes", {**BASIC_REQUEST, "from_revision": 1})
        self.assertEqual(diff["changes"], {"units": {"before": 1, "after": 2}})
        old = self.call("survey-lead", {**BASIC_REQUEST, "revision": 1})
        self.assertEqual(old["units"], 1)

    def test_bad_validity_range_is_rejected(self):
        original = STEPS[2]["data"]
        self.rejected("publish-lead", {**original, "valid_until": original["valid_from"]},
                      "invalid_action_input", 422)

    def test_closed_request_is_terminal(self):
        self.play(2)
        self.call("publish-lead", self.request_update(status="closed"))
        self.rejected("publish-lead", self.request_update(revision=3), "closed_request", 409)
