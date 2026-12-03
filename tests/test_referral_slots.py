from service.domain import referral_slots

from .domain_support import BASIC_REQUEST, CONFIRM, FIRST, HOLD, ITEM, DatabaseCase


class CommitmentTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.play(0, 1, 2, 3)

    def test_confirmed_hold_retains_decision_and_supply_revision(self):
        held, confirmed = self.play(6, 8)
        self.assertEqual(held["state"], "held")
        self.assertEqual(confirmed["state"], "committed")
        self.assertEqual(confirmed["decision_id"], FIRST["decision_id"])
        self.assertEqual(confirmed["item_revision"], 1)
        self.assertEqual(confirmed["request_revision"], 1)

    def test_duplicate_payload_holds_once(self):
        both = self.play(6, 6)
        self.assertEqual(*both)
        with self.app.storage.connection() as db:
            record = referral_slots.read(db, HOLD)
        self.assertEqual(record["commitment_id"], HOLD["commitment_id"])

    def test_audience_cannot_confirm_other_hold(self):
        self.play(6)
        self.rejected("confirm-referral", {**CONFIRM, "audience": "outside"}, "unknown_commitment", 404)

    def test_recall_between_hold_and_commit_blocks_dispatch(self):
        self.play(6)
        self.call("set-installer-status", {"item_id": ITEM, "expected_revision": 1, "status": "suspended"})
        self.rejected("confirm-referral", CONFIRM, "stale_supply", 409)
        read = self.call("referral-receipt", HOLD)
        self.assertEqual(read["state"], "held")

    def test_request_update_between_hold_and_commit(self):
        self.play(6)
        self.call("publish-lead", self.request_update(units=2))
        self.rejected("confirm-referral", CONFIRM, "stale_request", 409)

    def test_expired_hold_is_not_committable_and_can_be_swept(self):
        held = self.play(6)[0]
        after = held["expires_at"]
        self.rejected("confirm-referral", {**CONFIRM, "as_of": after}, "commitment_expired", 409)
        summary = self.call("expire-holds", {"audience": BASIC_REQUEST["audience"], "as_of": after})
        self.assertEqual(summary["expired"], 1)
        self.assertEqual(self.call("referral-receipt", HOLD)["state"], "expired")

    def test_one_request_cannot_hold_twice(self):
        self.play(6)
        self.rejected("hold-survey", {**HOLD, "commitment_id": "additional"}, "request_reserved", 409)

    def test_releasing_frees_capacity(self):
        self.play(6)
        self.call("cancel-referral", {**CONFIRM, "as_of": HOLD["as_of"]})
        decision = self.call("route-referral", {**FIRST, "decision_id": "fresh-slot"})
        self.assertEqual(decision["candidates"][0]["remaining"], 2)

    def test_desk_board_identifies_stale_pending_hold(self):
        self.play(6)
        self.call("publish-lead", self.request_update(units=2))
        board = self.call("commitment-board", {"audience": HOLD["audience"], "as_of": HOLD["as_of"]})
        record, = board["commitments"]
        self.assertEqual(record["state"], "held")
        self.assertEqual(record["effective_state"], "stale")
        self.assertEqual(record["current_request_revision"], 2)
