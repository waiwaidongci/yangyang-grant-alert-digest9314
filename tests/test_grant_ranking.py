from service.domain import notices, profiles, ranking
from tests._grant import BASE, CORRECTION, D1, D2, D3, GrantCase, PROFILE, WITHDRAW


class RankingTests(GrantCase):
    def setUp(self):
        super().setUp()
        self.seed()
        self.profile = profiles.read(self.db, PROFILE)

    def test_priority_and_region_populate_explanation(self):
        card = ranking.score(BASE, self.profile, D1)
        self.assertEqual(card["points"], 19)
        self.assertEqual(card["priority_topics"], ["workshops"])
        self.assertTrue(card["local"])
        self.assertTrue(card["due_within_week"])

    def test_ties_sorted_by_deadline_then_identifier(self):
        for identifier, until in (("early-event", D3), ("same-event", BASE["deadline"])):
            notices.publication(self.db, BASE | {"grant": identifier, "deadline": until}, "active")
        sorted_report = ranking.plan(notices.current(self.db, D1), self.profile | {"max_items": 4}, {}, D1)
        self.assertEqual([row["grant"] for row in sorted_report["items"]],
                         ["early-event", "same-event", "tool-share", "public-ramp"])

    def test_correction_goes_to_previous_reader_regardless_new_filter(self):
        old = ranking.discovery(BASE | {"checksum": "test"}, self.profile, D1)
        notices.publication(self.db, CORRECTION, "active")
        report = ranking.plan(notices.current(self.db, D2), self.profile, {"tool-share": old}, D2)
        first = report["items"][0]
        self.assertEqual(first["kind"], "correction")
        self.assertEqual(first["changed_fields"], ["region", "deadline"])
        self.assertFalse(first["eligible_now"])

    def test_tombstone_never_copies_old_summary(self):
        old = ranking.discovery(BASE | {"checksum": "test"}, self.profile, D1)
        notices.publication(self.db, CORRECTION, "active")
        notices.publication(self.db, WITHDRAW, "withdrawn")
        event = ranking.plan(notices.current(self.db, D3), self.profile, {"tool-share": old}, D3)["items"][0]
        self.assertEqual((event["kind"], event["previous_version"]), ("withdrawal", 1))
        self.assertNotIn("opportunity", event)
        self.assertEqual(ranking.load_distribution([event]), {"topics": {}, "regions": {}})

    def test_withdrawn_never_delivered_is_excluded(self):
        notices.publication(self.db, CORRECTION, "active")
        notices.publication(self.db, WITHDRAW, "withdrawn")
        result = ranking.plan(notices.current(self.db, D3), self.profile, {}, D3)
        self.assertEqual(result["withdrawals"], 0)
        self.assertEqual(result["excluded"]["withdrawn"], 1)

    def test_same_version_is_not_rediscovered(self):
        first = ranking.plan(notices.current(self.db, D1), self.profile, {}, D1)
        seen = {first["items"][0]["grant"]: first["items"][0]}
        second = ranking.plan(notices.current(self.db, D1), self.profile, seen, D1, allow_new=False)
        self.assertEqual(second["items"], [])
        self.assertEqual(second["not_selected"], 1)
        self.assertEqual(second["excluded"]["already-delivered"], 1)
