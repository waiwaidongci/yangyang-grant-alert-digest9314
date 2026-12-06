from service.domain import notices, profiles
from tests._grant import BASE, D1, D3, GrantCase, PROFILE


class ProfileTests(GrantCase):
    def test_validation_rejects_muting_followed_topic(self):
        with self.assertRaisesRegex(ValueError, "followed and muted"):
            profiles.preference(PROFILE | {"muted_topics": ["workshops"]})

    def test_priority_topics_are_a_subset(self):
        with self.assertRaisesRegex(ValueError, "also be followed"):
            profiles.preference(PROFILE | {"priority_topics": ["construction"]})

    def test_cutoff_at_exact_deadline_is_closed(self):
        profile = profiles.preference(PROFILE)
        record = BASE | {"state": "active", "deadline": D3}
        self.assertEqual(profiles.eligibility(profile, record, D3), ["closed"])

    def test_hard_exclusions_explain_region_applicant_and_muted_topic(self):
        record = BASE | {"state": "active", "topics": ["construction", "workshops"],
                         "region": "coast", "applicants": ["university"]}
        profile = profiles.preference(PROFILE)
        self.assertEqual(profiles.eligibility(profile, record, D1), ["region", "applicant", "muted-topic"])

    def test_utc_week_rollover(self):
        profile = profiles.preference(PROFILE | {"cadence": "weekly"})
        self.assertEqual(profiles.slot(profile, "2026-12-06T23:59:59Z"), "week:2026-11-30")
        self.assertEqual(profiles.slot(profile, "2026-12-07T00:00:00Z"), "week:2026-12-07")

    def test_preview_subscription_changes_without_mutating_saved_profile(self):
        self.seed()
        result = profiles.compare(self.db, {"subscriber": PROFILE["subscriber"], "as_of": D1,
                                            "proposed": {"regions": ["west-campus"]}})
        self.assertEqual(result["lost"], ["tool-share"])
        self.assertEqual(result["retained"], ["public-ramp"])
        self.assertEqual(profiles.read(self.db, PROFILE)["regions"], ["north-district"])
        self.assertEqual(len(notices.current(self.db, D1)), 2)

    def test_mutating_version_in_place_or_reversing_rejected(self):
        profiles.save(self.db, PROFILE | {"version": 2})
        for changes in ({"version": 2, "min_amount": 1}, {"version": 1}):
            with self.assertRaisesRegex(ValueError, "cannot move backward"):
                profiles.save(self.db, PROFILE | changes)
