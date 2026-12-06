"""Expose publication, personal selection, delivery receipts and live inbox actions."""
from . import delivery, notices, profiles, ranking


def configure(db):
    notices.configure(db)
    profiles.configure(db)
    delivery.configure(db)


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
    return delivery.current_plan(db, profile, time)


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
}

REPLAY_ACTIONS = ("publish_grant", "withdraw_grant")
