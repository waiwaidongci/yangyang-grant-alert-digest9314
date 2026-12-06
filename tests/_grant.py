import sqlite3
from unittest import TestCase

from service.domain import workflow


START = "2026-12-01T08:00:00Z"
D1 = "2026-12-01T12:00:00Z"
D2 = "2026-12-02T08:00:00Z"
D3 = "2026-12-03T08:00:00Z"
D4 = "2026-12-04T08:00:00Z"
LATER = "2026-12-14T08:00:00Z"
PROFILE = {"subscriber": "workshop-coop", "version": 1, "regions": ["north-district"],
           "applicants": ["cooperative"], "topics": ["workshops", "accessibility"],
           "priority_topics": ["workshops"], "muted_topics": ["construction"], "max_items": 1}
BASE = {"grant": "tool-share", "version": 1, "publisher": "civic-fund", "effective": START,
        "title": "Tool training and share", "description": "Community training for volunteer makers.",
        "region": "north-district", "deadline": "2026-12-08T08:00:00Z", "max_amount": 2000,
        "topics": ["workshops"], "applicants": ["cooperative"]}
SECOND = BASE | {"grant": "public-ramp", "title": "Public access lessons", "region": "national",
                 "deadline": LATER, "topics": ["accessibility"], "max_amount": 5000}
CORRECTION = BASE | {"version": 2, "effective": D2, "deadline": LATER, "region": "south-district"}
WITHDRAW = {"grant": "tool-share", "version": 3, "publisher": "civic-fund", "effective": D3,
            "reason": "The funding round has been cancelled."}


class GrantCase(TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.addCleanup(self.db.close)
        workflow.configure(self.db)

    def call(self, name, **data):
        return workflow.ACTIONS[name](self.db, data)

    def seed(self):
        self.call("save_subscription", **PROFILE)
        self.call("publish_grant", **BASE)
        self.call("publish_grant", **SECOND)

    def deliver(self, digest="first-digest", as_of=D1):
        return self.call("deliver_digest", subscriber="workshop-coop", digest=digest, as_of=as_of)

    def preview(self, date=None):
        return self.call("preview_digest", subscriber="workshop-coop", as_of=date or D1)
