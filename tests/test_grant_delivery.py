from service.domain import delivery
from tests._grant import CORRECTION, D1, D2, D3, GrantCase, PROFILE, WITHDRAW


class DeliveryTests(GrantCase):
    def setUp(self):
        super().setUp()
        self.seed()

    def test_preview_has_no_receipt_or_cadence_side_effect(self):
        self.assertEqual(self.preview()["items"][0]["grant"], "tool-share")
        self.assertFalse(delivery.slot_used(self.db, PROFILE["subscriber"], "day:2026-12-01"))
        self.assertEqual(delivery.seen(self.db, PROFILE["subscriber"]), {})

    def test_exact_digest_replay_preserves_immutable_opportunity(self):
        original = self.deliver()
        self.call("publish_grant", **CORRECTION)
        second = self.deliver()
        self.assertTrue(second["replayed"])
        self.assertEqual(original["items"], second["items"])
        with self.assertRaisesRegex(ValueError, "different time"):
            self.deliver(as_of=D2)

    def test_correction_updates_even_when_same_slot_already_used(self):
        self.deliver(as_of=D2)
        new_time = "2026-12-02T13:00:00Z"
        self.call("publish_grant", **(CORRECTION | {"effective": new_time}))
        update = self.deliver("update-digest", new_time)
        self.assertTrue(update["slot_used"])
        self.assertEqual(update["corrections"], 1)
        self.assertEqual(update["items"][0]["kind"], "correction")
        self.assertEqual(update["not_selected"], 1)

    def test_backward_timestamps_fail_without_receipt(self):
        self.deliver(as_of=D2)
        with self.assertRaisesRegex(ValueError, "backward"):
            self.deliver("past-digest", D1)
        self.assertEqual(delivery.subscription_ledger(self.db, PROFILE)["receipts"], 1)

    def test_history_cursor_handles_same_timestamp_deliveries(self):
        self.deliver("earlier", D1)
        self.deliver("later", D1)
        page = delivery.history(self.db, PROFILE | {"limit": 1})
        self.assertEqual([row["digest"] for row in page["digests"]], ["earlier"])
        following = delivery.history(self.db, PROFILE | {"limit": 1, "after": page["next_after"]})
        self.assertEqual([row["digest"] for row in following["digests"]], ["later"])
        self.assertIsNone(following["next_after"])

    def test_latest_item_is_tombstone_after_delivery(self):
        self.deliver()
        self.call("publish_grant", **CORRECTION)
        self.call("withdraw_grant", **WITHDRAW)
        result = self.deliver("withdrawal-note", D3)
        self.assertEqual(result["withdrawals"], 1)
        records = delivery.latest_items(self.db, PROFILE["subscriber"])
        self.assertEqual(next(item for item in records if item["grant"] == "tool-share")["delivered_by"],
                         "withdrawal-note")
