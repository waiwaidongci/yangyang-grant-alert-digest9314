"""Commit personalized digest receipts and retain ordered, replayable delivery history."""
import json

from . import notices, profiles, ranking, trial


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS grant_digests(
            subscriber TEXT NOT NULL REFERENCES grant_profiles(subscriber), digest TEXT NOT NULL,
            as_of TEXT NOT NULL, slot TEXT NOT NULL, profile_version INTEGER NOT NULL,
            entries TEXT NOT NULL, PRIMARY KEY(subscriber,digest)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS grant_delivered(
            subscriber TEXT NOT NULL, grant_id TEXT NOT NULL, version INTEGER NOT NULL,
            digest TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(subscriber,grant_id),
            FOREIGN KEY(subscriber,digest) REFERENCES grant_digests(subscriber,digest)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS grant_cadence(
            subscriber TEXT NOT NULL REFERENCES grant_profiles(subscriber), slot TEXT NOT NULL,
            PRIMARY KEY(subscriber,slot)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS grant_digests_clock ON grant_digests(subscriber,as_of,digest)")


def seen(db, subscriber):
    return {row["grant_id"]: json.loads(row["body"]) for row in db.execute(
        "SELECT grant_id,body FROM grant_delivered WHERE subscriber=?", (subscriber,),
    )}


def slot_used(db, subscriber, slot):
    return db.execute("SELECT 1 FROM grant_cadence WHERE subscriber=? AND slot=?", (subscriber, slot)).fetchone() is not None


def current_plan(db, profile, time, trial_id=None, ordering=None):
    subscriber = profile["subscriber"]
    slot = profiles.slot(profile, time)
    used = slot_used(db, subscriber, slot)
    comparison = trial.winner_for_plan(db, profile, time, trial_id) if profile["active"] else None
    explicit_board = trial.normalize_board(ordering, "ordering") if ordering is not None else None
    effective_board = explicit_board or (comparison["winner"] if comparison is not None else "existing")
    new_sort = trial.board_sort_key(effective_board)
    if profile["active"]:
        report = ranking.plan(notices.current(db, time), profile, seen(db, subscriber), time,
                             allow_new=not used, new_sort=new_sort)
    else:
        report = {"items": [], "not_selected": 0, "eligible_new": 0, "corrections": 0,
                  "withdrawals": 0, "excluded": {}}
    result = {"subscriber": subscriber, "profile_version": profile["version"], "as_of": time,
              "slot": slot, "active": profile["active"], "slot_used": used, **report}
    # The comparison only selects the ordering of NEW announcements; corrections
    # and withdrawals still lead the digest.  Without a trial (or with a tied
    # tally) the key is the existing production ordering.
    result["ordering"] = effective_board
    result["ordering_source"] = "explicit" if explicit_board is not None else (
        "trial" if comparison is not None else "default")
    if comparison is not None:
        result["comparison"] = comparison
        result["trial_id"] = comparison["trial_id"]
        result["winner"] = comparison["winner"]
        result["vote_tally"] = comparison["votes"]
        result["tie"] = comparison["tie"]
    elif explicit_board is not None:
        result["winner"] = explicit_board
    return result


def decode(row):
    record = json.loads(row["entries"])
    return {"digest": row["digest"], **record}


def deliver(db, data):
    profile = profiles.read(db, data)
    time = notices.now_value(data)
    identifier = notices.key(data.get("digest"), "digest identifier")
    subscriber = profile["subscriber"]
    existing = db.execute("SELECT * FROM grant_digests WHERE subscriber=? AND digest=?",
                          (subscriber, identifier)).fetchone()
    if existing:
        if "as_of" in data and time != existing["as_of"]:
            raise ValueError("Digest identifier already uses a different time")
        return {**decode(existing), "replayed": True}
    last = db.execute("SELECT MAX(as_of) FROM grant_digests WHERE subscriber=?", (subscriber,)).fetchone()[0]
    if last is not None and time < last:
        raise ValueError("Delivery times cannot move backward")
    report = current_plan(db, profile, time, trial_id=trial.trial_ref_from_data(data),
                          ordering=trial.ordering_from_data(data))
    db.execute("INSERT INTO grant_digests VALUES(?,?,?,?,?,?)", (
        subscriber, identifier, time, report["slot"], profile["version"],
        json.dumps(report, ensure_ascii=False, sort_keys=True),
    ))
    for event in report["items"]:
        db.execute("""
            INSERT INTO grant_delivered VALUES(?,?,?,?,?) ON CONFLICT(subscriber,grant_id)
            DO UPDATE SET version=excluded.version,digest=excluded.digest,body=excluded.body
        """, (subscriber, event["grant"], event["version"], identifier, json.dumps(event, ensure_ascii=False)))
    if any(row["kind"] == "new" for row in report["items"]):
        db.execute("INSERT OR IGNORE INTO grant_cadence VALUES(?,?)", (subscriber, report["slot"]))
    return {**report, "digest": identifier, "replayed": False}


def receipt(db, data):
    subscriber = notices.key(data.get("subscriber"), "subscriber")
    identifier = notices.key(data.get("digest"), "digest identifier")
    row = db.execute("SELECT * FROM grant_digests WHERE subscriber=? AND digest=?", (subscriber, identifier)).fetchone()
    if row is None:
        raise ValueError("Unknown digest receipt")
    return decode(row)


def history(db, data):
    subscriber = notices.key(data.get("subscriber"), "subscriber")
    limit = notices.integer(data.get("limit", 25), "limit", 1, 80)
    after = data.get("after")
    if after is not None:
        if not isinstance(after, dict):
            raise ValueError("Cursor requires timestamp and digest identifier")
        notices.timestamp(after.get("as_of"), "cursor time")
        cursor_time = after["as_of"]
        cursor_id = notices.key(after.get("digest"), "cursor digest")
    else:
        cursor_time = cursor_id = ""
    rows = db.execute("""
        SELECT * FROM grant_digests WHERE subscriber=? AND (as_of,digest)>(?,?)
        ORDER BY as_of,digest LIMIT ?
    """, (subscriber, cursor_time, cursor_id, limit + 1)).fetchall()
    briefs = []
    for row in rows[:limit]:
        delivery = decode(row)
        briefs.append({name: delivery[name] for name in ("digest", "as_of", "profile_version", "slot")}
                      | {**ranking.stats(delivery["items"])})
    next_after = {name: briefs[-1][name] for name in ("as_of", "digest")} if len(rows) > limit else None
    return {"subscriber": subscriber, "digests": briefs, "next_after": next_after}


def latest_items(db, subscriber):
    records = db.execute("SELECT digest,body FROM grant_delivered WHERE subscriber=? ORDER BY grant_id", (subscriber,))
    return [{**json.loads(row["body"]), "delivered_by": row["digest"]} for row in records]


def grants_delivered(db, data):
    profile = profiles.read(db, data)
    items = latest_items(db, profile["subscriber"])
    return {"subscriber": profile["subscriber"], "items": [
        {name: entry[name] for name in ("grant", "version", "kind", "delivered_by")} for entry in items
    ]}


def subscription_ledger(db, data):
    profile = profiles.read(db, data)
    subscriber = profile["subscriber"]
    rows = db.execute("SELECT as_of,digest,entries FROM grant_digests WHERE subscriber=? ORDER BY as_of,digest", (subscriber,))
    delivered = {"new": 0, "corrections": 0, "withdrawals": 0}
    receipts = 0
    latest = None
    for row in rows:
        tally = ranking.stats(decode(row)["items"])
        for name in delivered:
            delivered[name] += tally[name]
        receipts += 1
        latest = row["as_of"]
    return {"subscriber": subscriber, "version": profile["version"], "receipts": receipts,
            "last_delivery_at": latest, "delivered": delivered}
