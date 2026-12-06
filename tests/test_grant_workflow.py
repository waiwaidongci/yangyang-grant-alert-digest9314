from service.domain import workflow
from tests._grant import BASE, CORRECTION, D1, D2, D3, GrantCase, LATER, PROFILE, WITHDRAW


class WorkflowTests(GrantCase):
    def setUp(self):
        super().setUp()
        self.seed()

    def test_live_inbox_applies_correction_before_next_digest(self):
        self.deliver()
        self.call("publish_grant", **CORRECTION)
        view = workflow.inbox(self.db, PROFILE | {"as_of": D2})["items"][0]
        self.assertEqual(view["kind"], "correction")
        self.assertEqual(view["opportunity"]["deadline"], LATER)
        self.assertEqual(view["eligibility_flags"], ["region"])

    def test_live_inbox_only_returns_tombstone_after_effective_withdrawal(self):
        self.deliver()
        self.call("publish_grant", **CORRECTION)
        self.call("withdraw_grant", **WITHDRAW)
        now = self.call("current_inbox", **(PROFILE | {"as_of": D3}))
        self.assertEqual([(record["kind"], record["version"]) for record in now["items"]], [("withdrawal", 3)])
        self.assertNotIn(BASE["title"], str(now))
        self.assertEqual(self.call("current_inbox", **(PROFILE | {"as_of": D1}))["items"][0]["kind"], "new")

    def test_receipt_audit_reports_supersession_then_withdrawal(self):
        self.deliver()
        args = PROFILE | {"digest": "first-digest"}
        self.call("publish_grant", **CORRECTION)
        audit = self.call("audit_digest_sources", **(args | {"as_of": D2}))
        self.assertEqual(audit["items"][0]["state"], "superseded")
        self.call("withdraw_grant", **WITHDRAW)
        audit = self.call("audit_digest_sources", **(args | {"as_of": D3}))
        self.assertEqual(audit["items"][0]["state"], "withdrawn")

    def test_paused_subscriber_gains_no_new_deliveries_or_updates(self):
        self.deliver()
        self.call("save_subscription", **(PROFILE | {"version": 2, "active": False}))
        self.call("publish_grant", **CORRECTION)
        self.assertEqual(self.preview(D2)["items"], [])
        self.assertFalse(self.call("current_inbox", **(PROFILE | {"as_of": D2}))["active"])
        self.assertEqual(self.call("pending_updates", **(PROFILE | {"as_of": D2}))["updates"], [])

    def test_open_notices_filters_exact_deadline(self):
        result = self.call("available_grants", as_of=BASE["deadline"])
        self.assertEqual([row["grant"] for row in result["notices"]], ["public-ramp"])
        self.assertEqual(self.call("read_grant", grant="tool-share", as_of=BASE["deadline"])["state"], "closed")

    def test_receipt_breakdown_does_not_include_unselected_items(self):
        self.deliver()
        report = self.call("digest_breakdown", **(PROFILE | {"digest": "first-digest"}))
        self.assertEqual(report["topics"], {"workshops": 1})
        self.assertEqual(report["regions"], {"north-district": 1})
        self.assertEqual(report["latest_versions"], {"tool-share": 1})

    def test_audience_projection_excludes_pause_and_wrong_applicant(self):
        self.call("save_subscription", **(PROFILE | {"subscriber": "paused-group", "active": False}))
        self.call("save_subscription", **(PROFILE | {"subscriber": "university", "applicants": ["university"]}))
        audience = self.call("estimate_grant_audience", grant="tool-share", as_of=D1)
        self.assertEqual(audience["count"], 1)
        self.assertEqual(audience["subscribers"], [{"subscriber": "workshop-coop", "version": 1, "cadence": "daily"}])

    def test_pending_current_inbox_revision_does_not_change_delivered_version(self):
        self.deliver()
        self.call("publish_grant", **CORRECTION)
        snapshot = self.call("reconcile_inbox", subscriber="workshop-coop", as_of=D2)
        self.assertEqual(snapshot["status"], [
            {"grant": "tool-share", "delivered_version": 1, "live_version": 2, "state": "correction"},
        ])

    def test_cadence_reports_slot_usage_per_day(self):
        query = {"subscriber": "workshop-coop", "as_of": D1}
        self.assertFalse(self.call("subscriber_delivery_status", **query)["used"])
        self.deliver()
        self.assertTrue(self.call("subscriber_delivery_status", **query)["used"])
        self.assertFalse(self.call("subscriber_delivery_status", **(query | {"as_of": D2}))["used"])
