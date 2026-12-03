"""Fulfilment-based preferred installer and late receipt corrections."""
import unittest

from service.domain import preference
from service.errors import ServiceError

from .domain_support import DatabaseCase


SPEC = {
    "postcode_prefixes": ["ln", "ln5"], "certifications": ["heat-qualified"],
    "systems": ["air-source"], "available": ["2026-12-03T10:00:00Z", "2026-12-20T10:00:00Z"],
    "minimum_kw": 3, "maximum_kw": 18, "lead_days": 1,
    "last_capacity_update": "2026-12-03T10:00:00Z", "quote_floor": 4100,
}
CRITERIA = {
    "postcode": "ln57zy", "required_certificates": ["heat-qualified"],
    "system": "air-source", "power_kw": 10, "deadline": "2026-12-20T10:00:00Z",
    "budget": 7000, "allow_stale_capacity": "no",
}
MARKET = "eastern-grid"
DAYS = 86400


def at(seconds):
    """Epoch second at 2026-12-03T10:00:00Z, plus an offset."""
    return 1796292000 + seconds


def samples(completed, failed, unreported=0):
    outcomes = {}
    values = (["survey_completed"] * completed + ["capacity_mismatch"] * failed
              + [None] * unreported)
    for index, code in enumerate(values):
        if code is not None:
            outcomes[f"c{index}"] = code
    return preference.count([f"c{index}" for index in range(len(values))], outcomes)


class BoundsTests(unittest.TestCase):
    def test_no_samples_occupy_the_whole_interval(self):
        self.assertEqual(preference.bounds(preference.count([], {})),
                         (preference.Fraction(0), preference.Fraction(1)))

    def test_unreported_is_completed_for_upper_and_failed_for_lower(self):
        counts = samples(1, 1, 1)
        self.assertEqual(preference.bounds(counts),
                         (preference.Fraction(1, 3), preference.Fraction(2, 3)))
        self.assertEqual(preference.snapshot(counts)["interval"], [0.333333, 0.666667])

    def test_dominant_requires_strictly_beating_every_upper_bound(self):
        # [1, 1] against [1, 1]: a tie does not promote.
        self.assertIsNone(preference.dominant([("a", samples(1, 0)), ("b", samples(1, 0))]))
        # [1, 1] beats [1/3, 1/3] because the lower bound is strictly higher.
        self.assertEqual(preference.dominant([("low", samples(1, 2)), ("high", samples(1, 0))]),
                         "high")
        # An unreported opponent has upper bound 1.0, which blocks promotion.
        self.assertIsNone(preference.dominant([("low", samples(1, 0)), ("unknown", samples(0, 0, 1))]))
        # A supplier with no sample owns [0, 1] and blocks promotion too.
        self.assertIsNone(preference.dominant([("low", samples(1, 0)), ("empty", samples(0, 0))]))

    def test_promotion_keeps_base_order_for_the_rest(self):
        candidates = [
            {"item_id": "b", "score": 9, "_counts": samples(0, 1)},
            {"item_id": "a", "score": 5, "_counts": samples(1, 0)},
            {"item_id": "c", "score": 7, "_counts": samples(0, 1)},
        ]
        ordered = preference.rank(candidates)
        self.assertEqual([candidate["item_id"] for candidate in ordered], ["a", "b", "c"])
        self.assertEqual([candidate["preferred"] for candidate in ordered], [True, False, False])

    def test_lone_candidate_is_never_promoted_by_fulfilment(self):
        self.assertIsNone(preference.dominant([("only", samples(1, 0))]))
        self.assertIsNone(preference.dominant([]))

    def test_no_dominant_keeps_the_base_order(self):
        candidates = [
            {"item_id": "b", "score": 9, "_counts": preference.count([], {})},
            {"item_id": "a", "score": 5, "_counts": preference.count([], {})},
        ]
        ordered = preference.rank(candidates)
        self.assertEqual([candidate["item_id"] for candidate in ordered], ["b", "a"])
        self.assertEqual([candidate["preferred"] for candidate in ordered], [False, False])


class Fixture(DatabaseCase):
    def setUp(self):
        super().setUp()
        for item_id in ("alpha", "beta"):
            self.call("publish-installer", {"item_id": item_id, "market": MARKET, "revision": 1,
                                            "capacity": 5, "spec": SPEC})

    def lead(self, request_id, when, units=1):
        return self.call("publish-lead", {
            "request_id": request_id, "revision": 1, "audience": "desk", "market": MARKET,
            "valid_from": at(when - 100), "valid_until": at(when + 3600),
            "units": units, "criteria": CRITERIA,
        })

    def confirm(self, request_id, item_id, when, code=None):
        """Route, hold and confirm an appointment; report ``code`` when given."""
        self.lead(request_id, when)
        decision_id = request_id + "-decision"
        commitment = request_id + "-hold"
        self.call("route-referral", {"decision_id": decision_id, "request_id": request_id,
                                     "audience": "desk", "as_of": at(when)})
        self.call("hold-survey", {"commitment_id": commitment, "decision_id": decision_id,
                                  "request_id": request_id, "audience": "desk",
                                  "item_id": item_id, "as_of": at(when)})
        self.call("confirm-referral", {"commitment_id": commitment, "audience": "desk",
                                       "as_of": at(when + 1)})
        if code:
            self.call("report-survey", {"event_id": request_id + "-event",
                                        "commitment_id": commitment, "audience": "desk",
                                        "observed_at": at(when + 2), "code": code})
        return commitment


class FulfilmentRouting(Fixture):
    def setUp(self):
        super().setUp()
        # alpha completes one of three; beta completes one of one.
        self.confirm("lead-a0", "alpha", 100, "survey_completed")
        self.confirm("lead-a1", "alpha", 200, "capacity_mismatch")
        self.confirm("lead-a2", "alpha", 300, "capacity_mismatch")
        self.confirm("lead-b0", "beta", 400, "survey_completed")

    def route(self, when):
        self.lead("lead-final", when)
        return self.call("route-referral", {"decision_id": "shortlist", "request_id": "lead-final",
                                            "audience": "desk", "as_of": at(when)})

    def test_preferred_is_promoted_and_readback_reports_samples_and_intervals(self):
        decision = self.route(500)
        self.assertEqual(decision["preferred_item_id"], "beta")
        self.assertEqual(decision["item_ids"], ["beta", "alpha"])
        self.assertEqual(decision["samples"], {"beta": 1, "alpha": 3})
        self.assertEqual(decision["intervals"]["beta"], [1.0, 1.0])
        self.assertEqual(decision["intervals"]["alpha"], [0.333333, 0.333333])

    def test_installer_without_a_sample_blocks_any_promotion(self):
        self.call("publish-installer", {"item_id": "gamma", "market": MARKET, "revision": 1,
                                        "capacity": 5, "spec": {**SPEC, "quote_floor": 0}})
        decision = self.route(500)
        self.assertIsNone(decision["preferred_item_id"])
        self.assertEqual(decision["intervals"]["gamma"], [0.0, 1.0])

    def test_ambiguous_bounds_still_promote_when_strictly_better(self):
        # beta becomes [0.5, 1.0] and alpha's upper bound is 1/3, so beta is
        # still strictly better, but no longer certainly best.
        self.confirm("lead-b1", "beta", 450)
        decision = self.route(500)
        self.assertEqual(decision["preferred_item_id"], "beta")
        self.assertEqual(decision["intervals"]["beta"], [0.5, 1.0])
    def test_samples_only_count_the_sixty_day_window(self):
        # A 90-day-old appointment exists, but only inside the sixty-day
        # window before the shortlist is drawn. Publish alpha with an old
        # capacity time just for that appointment, then restore fresh supply.
        old_spec = {**SPEC, "last_capacity_update": at(-DAYS * 90 + 100)}
        self.call("publish-installer", {"item_id": "alpha", "market": MARKET, "revision": 2,
                                        "capacity": 5, "spec": old_spec})
        self.confirm("lead-old", "alpha", 100 - DAYS * 90, "survey_completed")
        self.call("publish-installer", {"item_id": "alpha", "market": MARKET, "revision": 3,
                                        "capacity": 5, "spec": SPEC})
        decision = self.route(500)
        self.assertEqual(decision["samples"]["alpha"], 3)
        self.assertEqual(decision["intervals"]["alpha"], [0.333333, 0.333333])


class LateCorrections(Fixture):
    def setUp(self):
        super().setUp()
        # alpha: 1 of 2 completed; beta: 0 of 2. Then alpha is [0.5, 0.5]
        # and beta is [0, 0], so alpha strictly wins and is promoted.
        self.confirm("lead-a0", "alpha", 100, "survey_completed")
        self.confirm("lead-a1", "alpha", 150, "capacity_mismatch")
        self.confirm("lead-b0", "beta", 200, "capacity_mismatch")
        self.confirm("lead-b1", "beta", 250, "capacity_mismatch")
        decision = self.route_edge()
        self.assertEqual(decision["preferred_item_id"], "alpha")

    def route_edge(self):
        self.lead("lead-final", 500)
        return self.call("route-referral", {"decision_id": "shortlist", "request_id": "lead-final",
                                            "audience": "desk", "as_of": at(500)})

    def correct(self, correction_id, commitment, code, when=152):
        return self.call("correct-survey-receipt", {
            "correction_id": correction_id, "commitment_id": commitment, "audience": "desk",
            "observed_at": at(when), "code": code})

    def review(self, result, decision_id="shortlist"):
        return next(review for review in result["reviews"]
                    if review["decision_id"] == decision_id)

    def test_correction_recomputes_against_the_original_sample_window(self):
        result = self.correct("fix-a0", "lead-a0-hold", "capacity_mismatch")
        self.assertIsNone(self.review(result)["preferred_item_id"])
        read = self.call("referral-shortlist", {"decision_id": "shortlist", "audience": "desk"})
        self.assertEqual(read["samples"], {"alpha": 2, "beta": 2})
        self.assertEqual(read["intervals"]["alpha"], [0.0, 0.0])
        self.assertEqual(read["intervals"]["beta"], [0.0, 0.0])

    def test_late_confirmation_counts_inside_the_original_window(self):
        self.correct("fix-b0", "lead-b0-hold", "survey_completed", when=252)
        read = self.call("referral-shortlist", {"decision_id": "shortlist", "audience": "desk"})
        self.assertEqual(read["intervals"]["beta"], [0.5, 0.5])
        self.assertIsNone(read["preferred_item_id"])  # alpha ties beta at 1/2

    def test_withdrawal_releases_unconfirmed_holds_and_keeps_confirmed_capacity(self):
        self.call("hold-survey", {"commitment_id": "alpha-extra", "decision_id": "shortlist",
                                  "request_id": "lead-final", "audience": "desk",
                                  "item_id": "alpha", "as_of": at(510)})
        result = self.correct("fix-a0", "lead-a0-hold", "capacity_mismatch")
        self.assertEqual(self.review(result)["withdrawn_item_id"], "alpha")
        self.assertEqual(self.review(result)["released"], 1)
        released = self.call("referral-receipt", {"commitment_id": "alpha-extra", "audience": "desk"})
        self.assertEqual(released["state"], "released")
        confirmed = self.call("referral-receipt", {"commitment_id": "lead-a0-hold", "audience": "desk"})
        self.assertEqual(confirmed["state"], "committed")

    def test_posting_order_decides_late_confirmation_and_correction(self):
        self.correct("fix-a0", "lead-a0-hold", "capacity_mismatch")
        self.call("correct-survey-receipt", {"correction_id": "fix-b1",
                                             "commitment_id": "lead-b1-hold", "audience": "desk",
                                             "observed_at": at(252), "code": "survey_completed"})
        read = self.call("referral-shortlist", {"decision_id": "shortlist", "audience": "desk"})
        self.assertEqual(read["intervals"]["alpha"], [0.0, 0.0])
        self.assertEqual(read["intervals"]["beta"], [0.5, 0.5])

    def test_correction_requires_an_existing_receipt(self):
        self.lead("lead-new", 600)
        self.call("route-referral", {"decision_id": "dec-new", "request_id": "lead-new",
                                     "audience": "desk", "as_of": at(600)})
        self.call("hold-survey", {"commitment_id": "new-hold", "decision_id": "dec-new",
                                  "request_id": "lead-new", "audience": "desk",
                                  "item_id": "beta", "as_of": at(600)})
        self.call("confirm-referral", {"commitment_id": "new-hold", "audience": "desk",
                                       "as_of": at(601)})
        with self.assertRaises(ServiceError) as refused:
            self.correct("fix-new", "new-hold", "survey_completed", when=602)
        self.assertEqual(refused.exception.code, "outcome_not_ready")

    def test_correction_is_idempotent_and_conflicting_input_is_rejected(self):
        self.correct("fix-a0", "lead-a0-hold", "capacity_mismatch")
        self.assertFalse(self.correct("fix-a0", "lead-a0-hold", "capacity_mismatch")["changed"])
        with self.assertRaises(ServiceError) as refused:
            self.correct("fix-a0", "lead-a0-hold", "survey_completed")
        self.assertEqual(refused.exception.code, "correction_conflict")

    def test_withdrawn_promotion_stays_disabled_after_a_flapping_correction(self):
        self.correct("fix-a0", "lead-a0-hold", "capacity_mismatch")
        self.correct("fix-a1", "lead-a1-hold", "survey_completed")  # alpha back to [0.5, 0.5]
        read = self.call("referral-shortlist", {"decision_id": "shortlist", "audience": "desk"})
        self.assertIsNone(read["preferred_item_id"])
        self.assertEqual(read["item_ids"], ["alpha", "beta"])  # base order, no re-promotion

    def test_withdrawn_preferred_hold_released_but_confirmed_capacity_stays_used(self):
        self.call("hold-survey", {"commitment_id": "alpha-extra", "decision_id": "shortlist",
                                  "request_id": "lead-final", "audience": "desk",
                                  "item_id": "alpha", "as_of": at(510)})
        self.correct("fix-a0", "lead-a0-hold", "capacity_mismatch")
        available = self.call("route-referral", {"decision_id": "probe", "request_id": "lead-final",
                                                 "audience": "desk", "as_of": at(520)})
        alpha, = [candidate for candidate in available["candidates"] if candidate["item_id"] == "alpha"]
        # Capacity 5, two confirmed bookings on alpha, the extra hold was freed.
        self.assertEqual(alpha["remaining"], 3)

    def test_concurrent_confirmation_and_correction_follow_posting_order(self):
        # A confirmation for a fresh appointment races the correction that
        # withdraws alpha's preference. The database serialises both under
        # one writer transaction: if the confirmation posts first the hold
        # commits; if the withdrawal posts first the unconfirmed hold is
        # released and the later confirmation is refused. Either way the
        # correction takes effect and is counted once.
        from concurrent.futures import ThreadPoolExecutor
        from service.errors import ServiceError

        self.lead("lead-race", 700)
        decision = self.call("route-referral", {"decision_id": "race-decision",
                                                "request_id": "lead-race", "audience": "desk",
                                                "as_of": at(700)})
        self.call("hold-survey", {"commitment_id": "race-hold", "decision_id": "race-decision",
                                  "request_id": "lead-race", "audience": "desk",
                                  "item_id": decision["preferred_item_id"], "as_of": at(700)})

        def confirm():
            return self.app.dispatch("confirm-referral", {"commitment_id": "race-hold",
                                                          "audience": "desk", "as_of": at(701)})

        def correct():
            return self.app.dispatch("correct-survey-receipt", {
                "correction_id": "fix-a0-race", "commitment_id": "lead-a0-hold",
                "audience": "desk", "observed_at": at(152), "code": "capacity_mismatch"})

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(confirm), pool.submit(correct)]
            errors = []
            for future in futures:
                try:
                    future.result()
                except ServiceError as exc:
                    errors.append(exc.code)
        self.assertLessEqual(len(errors), 1)
        self.assertTrue(set(errors) <= {"invalid_transition", "stale_supply", "request_reserved"})
        with self.app.storage.connection() as db:
            states = {row["commitment_id"]: row["state"] for row in
                      db.execute("SELECT commitment_id,state FROM referral_slots_ledger")}
            corrections = db.execute("SELECT count(*) FROM visit_receipt_corrections "
                                     "WHERE correction_id='fix-a0-race'").fetchone()[0]
        self.assertEqual(states["lead-a0-hold"], "committed")
        self.assertEqual(corrections, 1)
        if "invalid_transition" in errors:
            self.assertEqual(states["race-hold"], "released")
        else:
            self.assertEqual(states["race-hold"], "committed")
        read = self.call("referral-shortlist", {"decision_id": "shortlist", "audience": "desk"})
        self.assertEqual(read["intervals"]["alpha"], [0.0, 0.0])

    def test_effective_outcome_feeds_the_existing_adjustment(self):
        self.correct("fix-a0", "lead-a0-hold", "capacity_mismatch")
        performance = self.call("installer-performance", {
            "item_id": "alpha", "item_revision": 1, "as_of": at(400)})
        self.assertEqual(performance["codes"], {"capacity_mismatch": 2})
        self.assertLess(performance["adjustment"], 0)
