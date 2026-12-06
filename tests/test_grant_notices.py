from service.domain import notices
from tests._grant import BASE, CORRECTION, D1, D2, D3, GrantCase, WITHDRAW


class NoticeTests(GrantCase):
    def test_existing_edition_cannot_be_rewritten(self):
        first = notices.publication(self.db, BASE, "active")
        self.assertEqual(notices.publication(self.db, BASE, "active"), first)
        with self.assertRaisesRegex(ValueError, "immutable"):
            notices.publication(self.db, BASE | {"title": "Other"}, "active")

    def test_future_revision_does_not_hide_current_edition(self):
        notices.publication(self.db, BASE, "active")
        notices.publication(self.db, CORRECTION, "active")
        self.assertEqual(notices.current(self.db, D1)[0]["version"], 1)
        latest = notices.current(self.db, D2)[0]
        self.assertEqual(latest["version"], 2)
        self.assertEqual(latest["region"], "south-district")

    def test_versions_require_authority_and_effective_time_advancement(self):
        notices.publication(self.db, BASE, "active")
        for changes in ({"publisher": "another-fund"}, {"version": 3}, {"effective": BASE["effective"]}):
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(ValueError, "advance"):
                    notices.publication(self.db, CORRECTION | changes, "active")

    def test_withdrawal_cannot_resurrect_grant_identifier(self):
        notices.publication(self.db, BASE, "active")
        notices.publication(self.db, CORRECTION, "active")
        notices.publication(self.db, WITHDRAW, "withdrawn")
        record = notices.current(self.db, D3)[0]
        self.assertEqual(record["state"], "withdrawn")
        self.assertNotIn("title", record)
        with self.assertRaisesRegex(ValueError, "withdrawn"):
            notices.publication(self.db, CORRECTION | {"version": 4, "effective": "2026-12-03T10:00:00Z"}, "active")

    def test_invalid_utc_or_closed_new_notice_rejected(self):
        for change in ({"deadline": "2026-12-01 12:00:00"}, {"deadline": "2026-12-01T08:00:00Z"}):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    notices.publication(self.db, BASE | change, "active")
        self.assertEqual(notices.history(self.db, BASE)["editions"], [])

    def test_period_includes_equal_end_excludes_start_and_flags_limit(self):
        notices.publication(self.db, BASE, "active")
        notices.publication(self.db, CORRECTION, "active")
        notices.publication(self.db, WITHDRAW, "withdrawn")
        result = notices.period(self.db, {"after": BASE["effective"], "as_of": D3, "limit": 1})
        self.assertTrue(result["truncated"])
        self.assertEqual([row["version"] for row in result["editions"]], [2])
        second = notices.period(self.db, {"after": D2, "as_of": D3})
        self.assertEqual([row["version"] for row in second["editions"]], [3])
