"""Tests for the trial-send comparison (existing ranking vs deadline-first).

Covers the two-board lottery draft, amortized vote attribution across both first
players, late favorites against frozen boards, winner-driven normal digests,
tie fallback to the existing ordering, reversal before delivery, immutable
retries, and the vote/delivery commit race.
"""
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Thread
import json
import unittest

from service.application import Application
from service.domain import trial, workflow
from service.http_api import ApiServer
from service.scenario import load_steps, play
from tests._grant import GrantCase

T = "2026-12-01T12:00:00Z"
EFF = "2026-12-01T08:00:00Z"
PROFILE = {"subscriber": "trial-coop", "version": 1, "regions": ["north-district"],
           "applicants": ["cooperative"], "topics": ["workshops"],
           "priority_topics": ["workshops"], "muted_topics": [], "max_items": 5}

# Scores at T (core 5 + priority 7 = 12; local +4 for north-district; soon +3):
# beta  = 19, deadline 2026-12-03 (local + soon)
# alpha = 16, deadline 2026-12-10 (local)
# gamma = 15, deadline 2026-12-02 (national + soon)
# delta = 12, deadline 2026-12-20 (national)
GRANTS = [
    ("beta", "2026-12-03T08:00:00Z", "north-district", 3000),
    ("alpha", "2026-12-10T08:00:00Z", "north-district", 4000),
    ("gamma", "2026-12-02T08:00:00Z", "national", 2500),
    ("delta", "2026-12-20T08:00:00Z", "national", 1500),
]
EXISTING_ORDER = ["beta", "alpha", "gamma", "delta"]
DEADLINE_ORDER = ["gamma", "beta", "alpha", "delta"]
DRAFT_EXISTING_FIRST = [("existing", "beta"), ("deadline", "gamma"),
                        ("existing", "alpha"), ("deadline", "delta")]
DRAFT_DEADLINE_FIRST = [("deadline", "gamma"), ("existing", "beta"),
                        ("deadline", "alpha"), ("existing", "delta")]


class TrialComparisonTests(GrantCase):
    def setUp(self):
        super().setUp()
        self.call("save_subscription", **PROFILE)
        for grant, deadline, region, amount in GRANTS:
            self.call("publish_grant", grant=grant, version=1, publisher="civic-fund",
                      effective=EFF, title=grant.title(), description="trial fixture",
                      region=region, deadline=deadline, max_amount=amount,
                      topics=["workshops"], applicants=["cooperative"])

    def start(self, trial_id="t1", first="existing", **extra):
        data = {"subscriber": PROFILE["subscriber"], "as_of": T,
                "trial_id": trial_id, "first": first}
        data.update(extra)
        return self.call("start_trial", **data)

    def favorite(self, grant, favorite_id=None, trial_id="t1", **extra):
        data = {"subscriber": PROFILE["subscriber"], "trial_id": trial_id, "grant": grant}
        if favorite_id:
            data["favorite_id"] = favorite_id
        data.update(extra)
        return self.call("record_favorite", **data)

    def tally(self, trial_id="t1"):
        return self.call("trial_tally", subscriber=PROFILE["subscriber"], trial_id=trial_id)

    # -- board construction and lottery draft --------------------------------

    def test_two_boards_rank_same_eligible_universe_differently(self):
        doc = self.start()
        self.assertEqual(doc["boards"]["existing"], EXISTING_ORDER)
        self.assertEqual(doc["boards"]["deadline"], DEADLINE_ORDER)
        self.assertEqual([item["grant"] for item in doc["items"]],
                         [g for _, g in DRAFT_EXISTING_FIRST])
        self.assertEqual(doc["eligible_new"], 4)
        self.assertTrue(all(item["kind"] == "new" for item in doc["items"]))

    def test_explicit_first_player_drives_alternating_picks(self):
        existing_first = self.start("te", "existing")
        self.assertEqual(existing_first["first"], "existing")
        self.assertEqual(existing_first["draw"]["method"], "explicit")
        self.assertEqual([(p["board"], p["grant"]) for p in existing_first["order"]],
                         DRAFT_EXISTING_FIRST)
        deadline_first = self.start("td", "deadline")
        self.assertEqual(deadline_first["first"], "deadline")
        self.assertEqual([(p["board"], p["grant"]) for p in deadline_first["order"]],
                         DRAFT_DEADLINE_FIRST)
        # Each pick carries its board attribution on the list item too.
        self.assertEqual([(i["board"], i["grant"]) for i in deadline_first["items"]],
                         DRAFT_DEADLINE_FIRST)

    def test_chinese_and_alias_board_names_are_accepted(self):
        doc = self.start("tcn", "截止日优先")
        self.assertEqual(doc["first"], "deadline")
        self.assertEqual([p["grant"] for p in doc["order"]],
                         [g for _, g in DRAFT_DEADLINE_FIRST])
        self.assertEqual(self.start("talias", "deadline_first")["first"], "deadline")

    def test_seeded_draw_is_deterministic_and_fair(self):
        first = self.start("s1", seed=20261201)["first"]
        second = self.start("s2", seed=20261201)["first"]
        self.assertEqual(first, second)
        self.assertIn(first, ("existing", "deadline"))
        self.assertEqual(self.start("s3", seed="same-seed")["first"],
                         self.start("s4", seed="same-seed")["first"])

    def test_start_trial_with_same_id_is_an_idempotent_retry(self):
        first = self.start("retry", "existing")
        second = self.start("retry", "deadline")  # conflicting override ignored
        self.assertTrue(second["replayed"])
        self.assertEqual(second["first"], "existing")
        self.assertEqual(second["items"], first["items"])

    # -- amortized vote attribution ------------------------------------------

    def test_attribution_splits_only_grants_whose_picker_flips(self):
        doc = self.start()
        by_grant = {row["grant"]: row for row in doc["tally"]["attribution"]}
        # beta is picked by existing in both first-player situations.
        self.assertEqual(by_grant["beta"]["picked_by"],
                         {"existing_first": "existing", "deadline_first": "existing"})
        self.assertEqual(by_grant["beta"]["votes"], {"existing": 1.0, "deadline": 0.0})
        # gamma is picked by deadline in both.
        self.assertEqual(by_grant["gamma"]["votes"], {"existing": 0.0, "deadline": 1.0})
        # alpha and delta change picker with the draw -> equal half split.
        self.assertEqual(by_grant["alpha"]["votes"], {"existing": 0.5, "deadline": 0.5})
        self.assertEqual(by_grant["delta"]["votes"], {"existing": 0.5, "deadline": 0.5})

    def test_favorites_tally_amortized_votes_and_majority_wins(self):
        self.start()
        self.favorite("gamma", "fg1")
        self.favorite("gamma", "fg2")
        self.favorite("beta", "fb1")
        self.favorite("alpha", "fa1")  # split: 0.5/0.5
        result = self.tally()
        # existing: beta full (1) + alpha half (0.5) = 1.5
        # deadline: gamma twice (2) + alpha half (0.5) = 2.5
        self.assertEqual(result["vote_halves"], {"existing": 3, "deadline": 5})
        self.assertEqual(result["votes"], {"existing": 1.5, "deadline": 2.5})
        self.assertEqual(result["favorite_count"], 4)
        self.assertFalse(result["tie"])
        self.assertEqual(result["winner"], "deadline")
        # The record response already carries the decision.
        last = self.favorite("delta", "fd1")  # split adds 0.5/0.5
        self.assertEqual(last["votes"], {"existing": 2.0, "deadline": 3.0})
        self.assertEqual(last["winner"], "deadline")

    def test_exact_tie_falls_back_to_existing_order(self):
        self.start("tie")
        self.favorite("alpha", "fa", trial_id="tie")  # one split vote -> 0.5/0.5
        result = self.tally("tie")
        self.assertTrue(result["tie"])
        self.assertEqual(result["winner"], "existing")
        self.assertEqual(result["tie_breaks_to"], "existing")
        # A full vote on each board also ties 1-1.
        self.start("tie2")
        self.favorite("beta", "fb", trial_id="tie2")
        self.favorite("gamma", "fg", trial_id="tie2")
        result2 = self.tally("tie2")
        self.assertEqual(result2["votes"], {"existing": 1.0, "deadline": 1.0})
        self.assertTrue(result2["tie"])
        self.assertEqual(result2["winner"], "existing")

    def test_each_favorite_is_one_vote_and_ids_deduplicate(self):
        self.start()
        r1 = self.favorite("gamma")  # generated id
        r2 = self.favorite("gamma", favorite_id=r1["favorite_id"])
        self.assertTrue(r2["recorded"][0]["already"])
        self.assertEqual(self.tally()["favorite_count"], 1)
        # Reusing an id for a different grant is a conflict.
        with self.assertRaises(ValueError):
            self.favorite("beta", favorite_id=r1["favorite_id"])

    def test_batch_favorites_record_one_vote_each(self):
        self.start()
        result = self.call("record_favorite", subscriber=PROFILE["subscriber"],
                           trial_id="t1", grants=["gamma", {"grant": "beta"}, "alpha"])
        self.assertEqual(result["count"], 3)
        self.assertEqual(self.tally()["favorite_count"], 3)

    def test_favorite_must_belong_to_frozen_trial_and_trial_must_exist(self):
        self.start()
        with self.assertRaisesRegex(ValueError, "not part of the frozen trial"):
            self.favorite("unknown-grant", "fx")
        self.call("save_subscription", subscriber="other-coop", version=1,
                  regions=["north-district"], applicants=["cooperative"],
                  topics=["workshops"], max_items=5)
        with self.assertRaisesRegex(ValueError, "No trial comparison"):
            self.call("record_favorite", subscriber="other-coop", grant="gamma")

    # -- late records and frozen boards --------------------------------------

    def test_late_favorites_count_with_trial_time_boards(self):
        self.start()
        self.favorite("gamma", "early-g", as_of=T)
        # The world changes after the trial: gamma advances to v2 with a far
        # deadline and a new effective time.  The frozen boards must still rule.
        self.call("publish_grant", grant="gamma", version=2, publisher="civic-fund",
                  effective="2026-12-03T08:00:00Z", title="Gamma quick turn",
                  description="rescheduled", region="national",
                  deadline="2026-12-25T08:00:00Z", max_amount=2500,
                  topics=["workshops"], applicants=["cooperative"])
        late = self.favorite("gamma", "late-g", as_of="2026-12-10T08:00:00Z")
        self.assertEqual(late["tally"]["late_favorite_count"], 1)
        # Two gamma favorites, each attributed wholly to deadline (frozen map).
        self.assertEqual(late["votes"], {"existing": 0.0, "deadline": 2.0})
        # The trial document still shows the original frozen deadline board.
        doc = self.call("trial_tally", subscriber=PROFILE["subscriber"], trial_id="t1")
        self.assertEqual(doc["boards"]["deadline"], DEADLINE_ORDER)

    # -- integration with preview / normal delivery --------------------------

    def test_preview_and_delivery_follow_winning_board(self):
        self.start()
        self.favorite("gamma", "g1")
        self.favorite("gamma", "g2")  # deadline wins 2-0
        preview = self.call("preview_digest", subscriber=PROFILE["subscriber"], as_of=T)
        self.assertEqual(preview["ordering"], "deadline")
        self.assertEqual([item["grant"] for item in preview["items"]], DEADLINE_ORDER)
        delivered = self.call("deliver_digest", subscriber=PROFILE["subscriber"],
                              digest="winning-digest", as_of=T)
        self.assertFalse(delivered["replayed"])
        self.assertEqual(delivered["ordering"], "deadline")
        self.assertEqual([item["grant"] for item in delivered["items"]], DEADLINE_ORDER)
        self.assertEqual(delivered["winner"], "deadline")
        # Retrying the same receipt replays the frozen order unchanged.
        retry = self.call("deliver_digest", subscriber=PROFILE["subscriber"],
                          digest="winning-digest", as_of=T)
        self.assertTrue(retry["replayed"])
        self.assertEqual([item["grant"] for item in retry["items"]], DEADLINE_ORDER)

    def test_tied_tally_delivery_uses_existing_sort(self):
        self.start("tie")
        self.favorite("alpha", "fa", trial_id="tie")  # 0.5/0.5 tie
        delivered = self.call("deliver_digest", subscriber=PROFILE["subscriber"],
                             digest="tie-digest", as_of=T)
        self.assertEqual(delivered["ordering"], "existing")
        self.assertEqual([item["grant"] for item in delivered["items"]], EXISTING_ORDER)

    def test_reversal_after_preview_but_before_delivery_uses_new_winner(self):
        # No votes yet: tie -> existing.  Preview is a read with no side effects.
        self.start("flip")
        before = self.call("preview_digest", subscriber=PROFILE["subscriber"], as_of=T)
        self.assertEqual([item["grant"] for item in before["items"]], EXISTING_ORDER)
        # Supplementary votes flip the comparison to deadline.
        self.favorite("gamma", "flip1", trial_id="flip")
        self.favorite("gamma", "flip2", trial_id="flip")
        after_preview = self.call("preview_digest", subscriber=PROFILE["subscriber"], as_of=T)
        self.assertEqual(after_preview["ordering"], "deadline")
        self.assertEqual([item["grant"] for item in after_preview["items"]], DEADLINE_ORDER)
        # The first actual send happens after the reversal -> new winner order.
        delivered = self.call("deliver_digest", subscriber=PROFILE["subscriber"],
                              digest="flip-digest", as_of=T)
        self.assertEqual([item["grant"] for item in delivered["items"]], DEADLINE_ORDER)
        receipt = self.call("digest_receipt", subscriber=PROFILE["subscriber"],
                            digest="flip-digest")
        self.assertEqual([item["grant"] for item in receipt["items"]], DEADLINE_ORDER)

    def test_retrying_delivered_digest_after_reversal_keeps_old_order(self):
        self.start("old")
        first = self.call("deliver_digest", subscriber=PROFILE["subscriber"],
                          digest="already-sent", as_of=T)
        self.assertEqual([item["grant"] for item in first["items"]], EXISTING_ORDER)
        # Votes now reverse the winner.
        self.favorite("gamma", "rev1", trial_id="old")
        self.favorite("gamma", "rev2", trial_id="old")
        preview = self.call("preview_digest", subscriber=PROFILE["subscriber"], as_of=T)
        self.assertEqual(preview["ordering"], "deadline")
        # Retry of the already delivered list must not reorder.
        retry = self.call("deliver_digest", subscriber=PROFILE["subscriber"],
                          digest="already-sent", as_of=T)
        self.assertTrue(retry["replayed"])
        self.assertEqual([item["grant"] for item in retry["items"]], EXISTING_ORDER)

    def test_explicit_trial_id_on_delivery_selects_that_comparison(self):
        self.start("one")
        self.start("two")
        self.favorite("gamma", "g", trial_id="two")  # only trial two has votes
        plan_one = self.call("preview_digest", subscriber=PROFILE["subscriber"],
                             as_of=T, trial_id="one")
        self.assertEqual(plan_one["ordering"], "existing")
        plan_two = self.call("preview_digest", subscriber=PROFILE["subscriber"],
                            as_of=T, trial_id="two")
        self.assertEqual(plan_two["ordering"], "deadline")

    def test_without_any_trial_digest_keeps_legacy_order(self):
        preview = self.call("preview_digest", subscriber=PROFILE["subscriber"], as_of=T)
        self.assertEqual(preview["ordering"], "existing")
        self.assertEqual([item["grant"] for item in preview["items"]], EXISTING_ORDER)

    def test_explicit_ordering_override_takes_precedence(self):
        self.start()
        self.favorite("gamma", "g1")
        self.favorite("gamma", "g2")  # tally winner is deadline
        auto = self.call("preview_digest", subscriber=PROFILE["subscriber"], as_of=T)
        self.assertEqual(auto["ordering"], "deadline")
        forced = self.call("preview_digest", subscriber=PROFILE["subscriber"], as_of=T,
                           ordering="existing")
        self.assertEqual(forced["ordering"], "existing")
        self.assertEqual(forced["ordering_source"], "explicit")
        self.assertEqual([item["grant"] for item in forced["items"]], EXISTING_ORDER)
        forced_cn = self.call("preview_digest", subscriber=PROFILE["subscriber"], as_of=T,
                               board="截止日优先")
        self.assertEqual(forced_cn["ordering"], "deadline")
        with self.assertRaises(ValueError):
            self.call("preview_digest", subscriber=PROFILE["subscriber"], as_of=T,
                      ordering="bogus")

    def test_bare_id_is_favorite_id_not_trial_ref_and_string_draw_accepted(self):
        self.start()
        # A bare ``id`` on a favorite request names the vote record; the trial is
        # resolved via the subscriber's latest trial.
        result = self.call("record_favorite", subscriber=PROFILE["subscriber"],
                           grant="gamma", id="vote-bare-id")
        self.assertEqual(result["favorite_id"], "vote-bare-id")
        self.assertEqual(result["winner"], "deadline")
        # String ``draw`` and ``lottery`` spellings drive the first player.
        via_draw = self.call("start_trial", subscriber=PROFILE["subscriber"], as_of=T,
                              trial_id="draw-str", draw="deadline")
        self.assertEqual(via_draw["first"], "deadline")
        via_lottery = self.call("start_trial", subscriber=PROFILE["subscriber"], as_of=T,
                                 trial_id="lot-1", lottery="现有排序")
        self.assertEqual(via_lottery["first"], "existing")

    def test_actual_draw_attribution_is_reported_alongside_amortized(self):
        doc = self.start("act", "existing")
        # In the drawn existing-first draft gamma is picked by deadline.
        self.favorite("gamma", "ag1", trial_id="act")
        report = self.tally("act")
        self.assertEqual(report["votes"], {"existing": 0.0, "deadline": 1.0})
        self.assertEqual(report["actual_votes"], {"existing": 0, "deadline": 1})
        self.assertEqual(report["actual_winner"], "deadline")
        self.assertFalse(report["actual_tie"])
        self.assertEqual(doc["first"], "existing")  # document built before votes; same trial

    def test_list_favorites_returns_records_with_attribution(self):
        self.start()
        self.favorite("gamma", "lf1")
        self.favorite("alpha", "lf2")
        listing = self.call("list_favorites", subscriber=PROFILE["subscriber"], trial_id="t1")
        self.assertEqual(listing["count"], 2)
        self.assertEqual([row["grant"] for row in listing["favorites"]], ["gamma", "alpha"])
        self.assertIn("picked_by", listing["favorites"][0]["attribution"])
        alias_listing = workflow.ACTIONS["vote_records"](self.db, {
            "subscriber": PROFILE["subscriber"], "trial_id": "t1"})
        self.assertEqual(alias_listing["count"], 2)

    def test_action_aliases_and_shim_modules_resolve(self):
        for name in ("create_trial", "trial_digest", "run_trial", "preview_trial",
                     "create_trial_list", "start_trial_list"):
            self.assertIs(workflow.ACTIONS[name], workflow.ACTIONS["start_trial"])
        for name in ("add_favorite", "favorite_grant", "collect_grant", "cast_vote",
                     "supplement_vote", "late_favorite"):
            self.assertIs(workflow.ACTIONS[name], workflow.ACTIONS["record_favorite"])
        for name in ("trial_result", "get_trial", "read_trial", "vote_tally",
                     "tally_trial"):
            self.assertIs(workflow.ACTIONS[name], workflow.ACTIONS["trial_report"])
        for name in ("list_favorites", "trial_favorites", "list_votes", "vote_records"):
            self.assertIs(workflow.ACTIONS[name], workflow.ACTIONS["list_favorites"])
        from service.domain import trials, comparison, voting
        self.assertIs(trials.start_trial, trial.start_trial)
        self.assertIs(comparison.record_favorite, trial.record_favorite)
        self.assertIs(voting.trial_report, trial.trial_report)
        # Alias action actually executes through the registry.
        self.start()
        result = workflow.ACTIONS["add_favorite"](self.db, {
            "subscriber": PROFILE["subscriber"], "trial_id": "t1",
            "grant": "gamma", "favorite_id": "alias-vote"})
        self.assertEqual(result["winner"], "deadline")


class TrialScenarioFixtureTests(unittest.TestCase):
    def test_trial_demo_fixture_replays_through_real_actions(self):
        path = "fixtures/trial-demo.json"
        with TemporaryDirectory() as directory:
            app = Application(Path(directory) / "scenario.sqlite3",
                              workflow.configure, workflow.ACTIONS)
            steps = load_steps(path)
            result = play(app, steps)
            self.assertEqual(result["passed"], len(steps))
            self.assertTrue(all(step.action in workflow.ACTIONS for step in steps))


class TrialRaceTests(unittest.TestCase):
    """Supplementary vote vs digest send: commit order decides the outcome."""

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "race.sqlite3"
        self.app = Application(self.path, workflow.configure, workflow.ACTIONS,
                               workflow.REPLAY_ACTIONS)
        self.app.dispatch("save_subscription", PROFILE)
        for grant, deadline, region, amount in GRANTS:
            self.app.dispatch("publish_grant", {
                "grant": grant, "version": 1, "publisher": "civic-fund",
                "effective": EFF, "title": grant, "description": "race",
                "region": region, "deadline": deadline, "max_amount": amount,
                "topics": ["workshops"], "applicants": ["cooperative"]})
        self.app.dispatch("start_trial", {"subscriber": PROFILE["subscriber"],
                                          "as_of": T, "trial_id": "race-trial",
                                          "first": "existing"})

    def test_concurrent_vote_and_delivery_are_serialized_and_coherent(self):
        gate = Barrier(2)
        outcomes = {}

        def vote():
            gate.wait(timeout=10)
            result, _ = self.app.dispatch("record_favorite", {
                "subscriber": PROFILE["subscriber"], "trial_id": "race-trial",
                "grant": "gamma", "favorite_id": "race-vote"})
            outcomes["vote_winner"] = result["winner"]

        def deliver():
            gate.wait(timeout=10)
            result, _ = self.app.dispatch("deliver_digest", {
                "subscriber": PROFILE["subscriber"], "digest": "race-digest",
                "as_of": T})
            outcomes["order"] = [item["grant"] for item in result["items"]]
            outcomes["ordering"] = result["ordering"]

        threads = [Thread(target=vote), Thread(target=deliver)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(outcomes["vote_winner"], "deadline")
        self.assertIn(outcomes["order"], [DEADLINE_ORDER, EXISTING_ORDER])
        if outcomes["order"] == DEADLINE_ORDER:
            self.assertEqual(outcomes["ordering"], "deadline")
        else:
            self.assertEqual(outcomes["ordering"], "existing")
        # The committed receipt is immutable regardless of which transaction won.
        replay, app_replayed = self.app.dispatch("deliver_digest", {
            "subscriber": PROFILE["subscriber"], "digest": "race-digest", "as_of": T})
        self.assertFalse(app_replayed)  # no Idempotency-Key at the Application layer
        self.assertTrue(replay["replayed"])  # business receipt replay
        self.assertEqual([item["grant"] for item in replay["items"]], outcomes["order"])
        final, _ = self.app.dispatch("trial_tally", {
            "subscriber": PROFILE["subscriber"], "trial_id": "race-trial"})
        self.assertEqual(final["winner"], "deadline")


class TrialHttpContractTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.app = Application(Path(self.directory.name) / "http.sqlite3",
                               workflow.configure, workflow.ACTIONS,
                               workflow.REPLAY_ACTIONS)
        self.api = ApiServer(("127.0.0.1", 0), self.app)
        self.addCleanup(self.api.server_close)
        worker = Thread(target=self.api.serve_forever, kwargs={"poll_interval": 0.02},
                        daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.api.shutdown)
        self.base = f"http://127.0.0.1:{self.api.server_address[1]}"

    def post(self, action, payload):
        conn = HTTPConnection("127.0.0.1", self.api.server_address[1], timeout=5)
        self.addCleanup(conn.close)
        body = json.dumps(payload).encode()
        conn.request("POST", f"/v1/actions/{action}", body=body,
                     headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def test_trial_actions_are_discovered_and_reachable_over_http(self):
        conn = HTTPConnection("127.0.0.1", self.api.server_address[1], timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", "/v1/actions")
        actions = json.loads(conn.getresponse().read())["actions"]
        for name in ("start_trial", "record_favorite", "trial_tally", "list_trials",
                     "add_favorite", "vote_tally"):
            self.assertIn(name, actions)
        self.app.dispatch("save_subscription", PROFILE)
        for grant, deadline, region, amount in GRANTS[:2]:
            self.app.dispatch("publish_grant", {
                "grant": grant, "version": 1, "publisher": "civic-fund",
                "effective": EFF, "title": grant, "description": "http",
                "region": region, "deadline": deadline, "max_amount": amount,
                "topics": ["workshops"], "applicants": ["cooperative"]})
        status, body = self.post("start_trial", {"subscriber": PROFILE["subscriber"],
                                                "as_of": T, "trial_id": "http-trial",
                                                "first": "existing"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"]["draft_order"], ["beta", "alpha"])
        status, body = self.post("add_favorite", {"subscriber": PROFILE["subscriber"],
                                                  "trial_id": "http-trial",
                                                  "grant": "alpha"})
        self.assertEqual(status, 200, body)
        # With two grants the boards share the order [beta, alpha]; alpha is
        # picked by deadline in the existing-first draft and by existing in the
        # deadline-first draft, so one favorite splits 0.5/0.5 -> tie -> existing.
        self.assertEqual(body["result"]["winner"], "existing")
        self.assertTrue(body["result"]["tie"])


if __name__ == "__main__":
    unittest.main()
