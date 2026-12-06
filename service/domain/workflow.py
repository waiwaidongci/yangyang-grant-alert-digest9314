"""Expose publication, personal selection, delivery receipts and live inbox actions."""
from . import delivery, notices, profiles, ranking, trial


def configure(db):
    notices.configure(db)
    profiles.configure(db)
    delivery.configure(db)
    trial.configure(db)


def publish(db, data):
    return notices.publication(db, data, "active")


def withdraw(db, data):
    return notices.publication(db, data, "withdrawn")


def read_notice(db, data):
    identifier = notices.key(data.get("grant"), "grant")
    time = notices.now_value(data)
    rows = notices.current(db, time, identifier)
    if not rows:
        return {"grant": identifier, "state": "unpublished", "as_of": time}
    latest = rows[0]
    if latest["state"] == "active" and latest["deadline"] <= time:
        latest["state"] = "closed"
    return {**latest, "as_of": time}


def preview(db, data):
    profile = profiles.read(db, data)
    time = notices.now_value(data)
    return delivery.current_plan(db, profile, time,
                                 trial_id=trial.trial_ref_from_data(data),
                                 ordering=trial.ordering_from_data(data))


def explain(db, data):
    profile = profiles.read(db, data)
    moment = notices.now_value(data)
    if not profile["active"]:
        return {"subscriber": profile["subscriber"], "active": False, "decisions": []}
    records = notices.current(db, moment)
    historic = delivery.seen(db, profile["subscriber"])
    return {"subscriber": profile["subscriber"], "active": True, "decisions": ranking.explanations(
        records, profile, historic, moment,
    )}


def audit_receipt(db, data):
    received = delivery.receipt(db, data)
    time = notices.now_value(data)
    live = {row["grant"]: row for row in notices.current(db, time)}
    output = [ranking.audit_item(item, live.get(item["grant"]), time) for item in received["items"]]
    return {"digest": received["digest"], "subscriber": received["subscriber"], "as_of": time, "items": output}


def inbox(db, data):
    profile = profiles.read(db, data)
    time = notices.now_value(data)
    delivered = delivery.latest_items(db, profile["subscriber"]) if profile["active"] else []
    live = {row["grant"]: row for row in notices.current(db, time)}
    items = [item for entry in delivered if (item := ranking.live_item(entry, live.get(entry["grant"]), profile, time))]
    return {"subscriber": profile["subscriber"], "active": profile["active"], "as_of": time, "items": items}


def open_notices(db, data):
    when = notices.now_value(data)
    region = data.get("region")
    if region is not None:
        region = notices.key(region, "region")
    return {"as_of": when, "notices": notices.read_open(db, when, region)}


def correction_queue(db, data):
    profile = profiles.read(db, data)
    time = notices.now_value(data)
    report = delivery.current_plan(db, profile, time)
    updates = [item for item in report["items"] if item["kind"] in ("correction", "withdrawal")]
    return {"subscriber": profile["subscriber"], "as_of": time, "updates": updates,
            "corrections": report["corrections"], "withdrawals": report["withdrawals"]}


def digest_breakdown(db, data):
    receipt = delivery.receipt(db, data)
    return {"digest": receipt["digest"], "subscriber": receipt["subscriber"],
            **ranking.stats(receipt["items"]), **ranking.load_distribution(receipt["items"])}


def estimate_audience(db, data):
    identifier = notices.key(data.get("grant"), "grant")
    time = notices.now_value(data)
    editions = notices.current(db, time, identifier)
    if not editions:
        return {"grant": identifier, "state": "unpublished", "subscribers": []}
    current = editions[0]
    audience = list(profiles.audience(db, current, time))
    return {"grant": identifier, "revision": current["version"], "state": current["state"],
            "subscribers": audience, "count": len(audience)}


def inbox_reconciliation(db, data):
    current = inbox(db, data)
    latest = delivery.grants_delivered(db, data)
    old = {entry["grant"]: entry for entry in latest["items"]}
    live = {entry["grant"]: entry for entry in current["items"]}
    changes = []
    for grant, prior in old.items():
        newest = live.get(grant)
        if newest is None:
            status = "inactive" if not current["active"] else "not-current"
        else:
            status = "same" if prior["version"] == newest["version"] else newest["kind"]
        changes.append({"grant": grant, "delivered_version": prior["version"],
                        "live_version": newest["version"] if newest else None, "state": status})
    return {"subscriber": current["subscriber"], "as_of": current["as_of"], "status": changes}


def subscriber_delivery_status(db, data):
    profile = profiles.read(db, data)
    moment = notices.now_value(data)
    slot = profiles.slot(profile, moment)
    return {"subscriber": profile["subscriber"], "slot": slot, "cadence": profile["cadence"],
            "profile_version": profile["version"], "used": delivery.slot_used(db, profile["subscriber"], slot)}


ACTIONS = {
    "publish_grant": publish,
    "withdraw_grant": withdraw,
    "read_grant": read_notice,
    "grant_editions": notices.history,
    "publication_changes": notices.period,
    "available_grants": open_notices,
    "save_subscription": profiles.save,
    "read_subscription": profiles.read,
    "list_subscriptions": profiles.directory,
    "compare_subscription": profiles.compare,
    "preview_digest": preview,
    "explain_grant_matches": explain,
    "estimate_grant_audience": estimate_audience,
    "deliver_digest": delivery.deliver,
    "digest_receipt": delivery.receipt,
    "delivery_history": delivery.history,
    "subscription_ledger": delivery.subscription_ledger,
    "subscriber_delivery_status": subscriber_delivery_status,
    "delivered_grants": delivery.grants_delivered,
    "digest_breakdown": digest_breakdown,
    "audit_digest_sources": audit_receipt,
    "current_inbox": inbox,
    "reconcile_inbox": inbox_reconciliation,
    "pending_updates": correction_queue,
    # Trial-send comparison: two boards, lottery draft, favorites as votes.
    "start_trial": trial.start_trial,
    "create_trial": trial.start_trial,
    "create_trial_digest": trial.start_trial,
    "start_trial_digest": trial.start_trial,
    "trial_digest": trial.start_trial,
    "run_trial": trial.start_trial,
    "run_trial_comparison": trial.start_trial,
    "trial_comparison": trial.start_trial,
    "compare_orderings": trial.start_trial,
    "compare_ranking_modes": trial.start_trial,
    "begin_trial": trial.start_trial,
    "open_trial": trial.start_trial,
    "build_trial": trial.start_trial,
    "launch_trial": trial.start_trial,
    "new_trial": trial.start_trial,
    "start_comparison": trial.start_trial,
    "create_comparison": trial.start_trial,
    "preview_trial": trial.start_trial,
    "trial_preview": trial.start_trial,
    "generate_trial_list": trial.start_trial,
    "draft_trial": trial.start_trial,
    "draw_trial": trial.start_trial,
    "start_ab_test": trial.start_trial,
    "ab_test": trial.start_trial,
    "compare_sorts": trial.start_trial,
    "compare_rankings": trial.start_trial,
    "record_favorite": trial.record_favorite,
    "add_favorite": trial.record_favorite,
    "favorite_grant": trial.record_favorite,
    "favorite_notice": trial.record_favorite,
    "record_favorite_grant": trial.record_favorite,
    "collect_grant": trial.record_favorite,
    "collect_notice": trial.record_favorite,
    "record_collection": trial.record_favorite,
    "add_collection": trial.record_favorite,
    "save_favorite": trial.record_favorite,
    "mark_favorite": trial.record_favorite,
    "create_favorite": trial.record_favorite,
    "favorite": trial.record_favorite,
    "collect": trial.record_favorite,
    "cast_vote": trial.record_favorite,
    "add_vote": trial.record_favorite,
    "record_vote": trial.record_favorite,
    "submit_vote": trial.record_favorite,
    "supplement_vote": trial.record_favorite,
    "add_supplementary_vote": trial.record_favorite,
    "supplement_favorite": trial.record_favorite,
    "record_late_favorite": trial.record_favorite,
    "late_favorite": trial.record_favorite,
    "trial_tally": trial.trial_report,
    "trial_result": trial.trial_report,
    "trial_list": trial.start_trial,
    "get_trial": trial.trial_report,
    "get_trial_detail": trial.trial_report,
    "trial_detail": trial.trial_report,
    "read_trial_detail": trial.trial_report,
    "read_trial": trial.trial_report,
    "trial_report": trial.trial_report,
    "trial_status": trial.trial_report,
    "trial_votes": trial.trial_report,
    "get_trial_votes": trial.trial_report,
    "get_vote_tally": trial.trial_report,
    "vote_tally": trial.trial_report,
    "tally_trial": trial.trial_report,
    "trial_summary": trial.trial_report,
    "comparison_result": trial.trial_report,
    "get_trial_result": trial.trial_report,
    "read_trial_tally": trial.trial_report,
    "trial_scoreboard": trial.trial_report,
    "board_tally": trial.trial_report,
    "get_trial_list": trial.trial_report,
    "list_trials": trial.list_trials,
    "trial_lists": trial.list_trials,
    "list_trial_lists": trial.list_trials,
    "list_trial_results": trial.list_trials,
    "trials": trial.list_trials,
    "comparisons": trial.list_trials,
    "list_comparisons": trial.list_trials,
    "list_favorites": trial.list_favorites,
    "trial_favorites": trial.list_favorites,
    "list_trial_favorites": trial.list_favorites,
    "favorite_list": trial.list_favorites,
    "list_votes": trial.list_favorites,
    "vote_records": trial.list_favorites,
    "create_trial_list": trial.start_trial,
    "start_trial_list": trial.start_trial,
    "create_trial_comparison": trial.start_trial,
    "run_comparison": trial.start_trial,
    "preview_trial_digest": trial.start_trial,
}

REPLAY_ACTIONS = ("publish_grant", "withdraw_grant",
                  "start_trial", "create_trial", "create_trial_digest",
                  "start_trial_digest", "trial_digest", "run_trial",
                  "run_trial_comparison", "trial_comparison", "compare_orderings",
                  "compare_ranking_modes", "begin_trial", "open_trial", "build_trial",
                  "launch_trial", "new_trial", "start_comparison", "create_comparison",
                  "preview_trial", "trial_preview", "generate_trial_list",
                  "draft_trial", "draw_trial", "start_ab_test", "ab_test",
                  "compare_sorts", "compare_rankings",
                  "create_trial_list", "start_trial_list",
                  "create_trial_comparison", "run_comparison",
                  "preview_trial_digest",
                  "record_favorite", "add_favorite", "favorite_grant", "favorite_notice",
                  "record_favorite_grant", "collect_grant", "collect_notice",
                  "record_collection", "add_collection", "save_favorite",
                  "mark_favorite", "create_favorite", "favorite", "collect",
                  "cast_vote", "add_vote", "record_vote", "submit_vote",
                  "supplement_vote", "add_supplementary_vote", "supplement_favorite",
                  "record_late_favorite", "late_favorite")
