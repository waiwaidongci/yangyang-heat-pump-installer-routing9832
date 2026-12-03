import unittest

from service.domain import installer_roster, routing

from .domain_support import STEPS


class RoutingRules(unittest.TestCase):
    def setUp(self):
        self.spec = installer_roster.validate_spec(STEPS[0]["data"]["spec"])
        self.now = self.spec["last_capacity_update"]
        self.criteria = {
            **STEPS[2]["data"]["criteria"],
            "deadline": self.spec["available"][1],
        }

    def test_specificity_keeps_longest_matching_prefix(self):
        self.assertEqual(routing.postcode_specificity("ln57zy", ["l", "ln5", "n57"]), 3)
        self.assertEqual(routing.postcode_specificity("ln57zy", ["n57"]), 0)

    def test_stale_capacity_permitted_only_with_explicit_confirmation(self):
        stale = {**self.spec, "last_capacity_update": self.now - 15 * routing.DAY}
        self.assertEqual(routing.measure(stale, self.criteria, self.now), "outdated_capacity")
        permitted = routing.measure(stale, {**self.criteria, "allow_stale_capacity": "yes"}, self.now)
        self.assertTrue(permitted["details"]["capacity_confirmation_required"])
        self.assertLess(permitted["components"]["capacity_recency"], 5)

    def test_future_update_is_an_invalid_capacity_source(self):
        future = {**self.spec, "last_capacity_update": self.now + 1}
        self.assertEqual(routing.measure(future, self.criteria, self.now), "future_capacity_report")

    def test_required_qualification_cannot_be_compensated_by_proximity(self):
        requirement = {**self.criteria, "required_certificates": ["industrial-qualification"]}
        self.assertEqual(routing.measure(self.spec, requirement, self.now), "missing_certification")

    def test_availability_window_end_is_exclusive(self):
        spec = {**self.spec, "available": [self.now, self.now + routing.DAY]}
        self.assertIsNone(routing.dispatch_window(spec, self.now + 2 * routing.DAY, self.now))

    def test_reversed_power_band_is_isolated(self):
        faulty = {**self.spec, "minimum_kw": 15, "maximum_kw": 9}
        self.assertEqual(routing.measure(faulty, self.criteria, self.now), "contradictory_load_range")
