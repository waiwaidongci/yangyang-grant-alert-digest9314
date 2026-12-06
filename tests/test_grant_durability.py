from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase

from service.application import Application
from service.domain import workflow
from service.errors import ServiceError
from tests._grant import BASE, CORRECTION, D1, D2, D3, PROFILE, SECOND, WITHDRAW


class PersistenceTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.storage = Path(temporary.name) / "grant.sqlite3"
        self.open()
        self.call("save_subscription", **PROFILE)
        self.call("publish_grant", **BASE)
        self.call("publish_grant", **SECOND)

    def open(self):
        self.app = Application(self.storage, workflow.configure, workflow.ACTIONS, workflow.REPLAY_ACTIONS)

    def call(self, name, *, request_id=None, **data):
        return self.app.dispatch(name, data, request_id)[0]

    def digest(self, name, date):
        return self.call("deliver_digest", subscriber=PROFILE["subscriber"], digest=name, as_of=date)

    def test_subscriber_deduplication_remains_after_restart(self):
        first = self.digest("before", D1)
        self.open()
        second = self.digest("after", D2)
        self.assertEqual([row["grant"] for row in first["items"]], ["tool-share"])
        self.assertEqual([row["grant"] for row in second["items"]], ["public-ramp"])
        stats = self.call("subscription_ledger", subscriber=PROFILE["subscriber"])
        self.assertEqual(stats["delivered"], {"new": 2, "corrections": 0, "withdrawals": 0})

    def test_concurrent_deliveries_send_new_cards_once(self):
        gate = Barrier(2)

        def run_digest(name):
            gate.wait(timeout=10)
            return self.digest(name, D1)

        with ThreadPoolExecutor(max_workers=2) as executor:
            reports = list(executor.map(run_digest, ("first-job", "second-job")))
        self.assertEqual(sorted(len(item["items"]) for item in reports), [0, 1])
        self.assertEqual(sum(item["slot_used"] for item in reports), 1)

    def test_publication_update_appears_despite_read_request_id_reuse(self):
        self.digest("initial", D1)
        self.call("publish_grant", **CORRECTION)
        args = {"subscriber": PROFILE["subscriber"], "as_of": D3, "request_id": "inbox-query"}
        before = self.call("current_inbox", **args)
        self.assertEqual(before["items"][0]["kind"], "correction")
        self.call("withdraw_grant", **WITHDRAW)
        self.open()
        after = self.call("current_inbox", **args)
        self.assertEqual(after["items"][0]["kind"], "withdrawal")

    def test_invalid_publisher_has_no_side_effects(self):
        audit = self.app.recent_actions()
        with self.assertRaises(ServiceError):
            self.call("publish_grant", **(CORRECTION | {"publisher": "civic-fake"}))
        self.assertEqual(self.app.recent_actions(), audit)
        self.assertEqual(self.call("read_grant", grant="tool-share", as_of=D3)["version"], 1)
