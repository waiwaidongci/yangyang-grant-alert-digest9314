"""Own subscriber matching rules, cadence and exclusion preferences."""
import json
from datetime import timedelta
from hashlib import sha256

from . import notices


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS grant_profiles(
            subscriber TEXT PRIMARY KEY, version INTEGER NOT NULL, settings TEXT NOT NULL, checksum TEXT NOT NULL
        )
    """)


def preference(data):
    regions = notices.keys(data.get("regions", []), "regions")
    applicants = notices.keys(data.get("applicants", []), "applicants")
    topics = notices.keys(data.get("topics", []), "subscribed topics")
    blocked = notices.keys(data.get("muted_topics", []), "muted topics")
    if not regions or not applicants or not topics:
        raise ValueError("Regions, applicant types, and at least one topic are required")
    if set(topics) & set(blocked):
        raise ValueError("A topic cannot be both followed and muted")
    boosts = notices.keys(data.get("priority_topics", []), "priority topics")
    if not set(boosts) <= set(topics):
        raise ValueError("Priority topics must also be followed")
    active = data.get("active", True)
    if type(active) is not bool:
        raise ValueError("active must be boolean")
    cadence = data.get("cadence", "daily")
    if cadence not in ("daily", "weekly"):
        raise ValueError("cadence must be daily or weekly")
    return {"regions": regions, "applicants": applicants, "topics": topics, "muted_topics": blocked,
            "priority_topics": boosts, "active": active, "cadence": cadence,
            "min_amount": notices.integer(data.get("min_amount", 0), "min_amount", 0, 100_000_000),
            "lookahead_days": notices.integer(data.get("lookahead_days", 30), "lookahead_days", 1, 90),
            "max_items": notices.integer(data.get("max_items", 5), "max_items", 1, 20)}


def save(db, data):
    subscriber = notices.key(data.get("subscriber"), "subscriber")
    version = notices.integer(data.get("version"), "version", 1, 1_000_000)
    settings = preference(data)
    encoded = json.dumps(settings, sort_keys=True, separators=(",", ":"))
    checksum = sha256(encoded.encode()).hexdigest()
    previous = db.execute("SELECT version,checksum FROM grant_profiles WHERE subscriber=?", (subscriber,)).fetchone()
    if previous and (version < previous["version"] or (version == previous["version"] and checksum != previous["checksum"])):
        raise ValueError("Subscription revisions cannot move backward or be overwritten")
    db.execute("""
        INSERT INTO grant_profiles VALUES(?,?,?,?) ON CONFLICT(subscriber)
        DO UPDATE SET version=excluded.version,settings=excluded.settings,checksum=excluded.checksum
    """, (subscriber, version, encoded, checksum))
    return {"subscriber": subscriber, "version": version, "active": settings["active"], "checksum": checksum}


def read(db, data):
    subscriber = notices.key(data.get("subscriber"), "subscriber")
    record = db.execute("SELECT * FROM grant_profiles WHERE subscriber=?", (subscriber,)).fetchone()
    if record is None:
        raise ValueError("Unknown subscription")
    return {"subscriber": subscriber, "version": record["version"], "checksum": record["checksum"],
            **json.loads(record["settings"])}


def slot(profile, time):
    day = notices.timestamp(time, "as_of").date()
    if profile["cadence"] == "weekly":
        monday = day - timedelta(days=day.weekday())
        return "week:" + monday.isoformat()
    return "day:" + day.isoformat()


def eligibility(profile, record, time):
    if record["state"] != "active":
        return ["withdrawn"]
    now = notices.timestamp(time, "as_of")
    deadline = notices.timestamp(record["deadline"], "deadline")
    remaining = deadline - now
    reasons = []
    if deadline <= now:
        reasons.append("closed")
    elif remaining > timedelta(days=profile["lookahead_days"]):
        reasons.append("outside-window")
    if record["region"] not in profile["regions"] and record["region"] != "national":
        reasons.append("region")
    if not set(record["applicants"]) & set(profile["applicants"]):
        reasons.append("applicant")
    tags = set(record["topics"])
    if tags & set(profile["muted_topics"]):
        reasons.append("muted-topic")
    if not tags & set(profile["topics"]):
        reasons.append("topic")
    if record["max_amount"] < profile["min_amount"]:
        reasons.append("amount")
    return reasons


def directory(db, data):
    active_only = data.get("active_only", True)
    if type(active_only) is not bool:
        raise ValueError("active_only must be boolean")
    try:
        topic = notices.key(data["topic"], "topic")
    except KeyError:
        topic = None
    rows = db.execute("SELECT subscriber,version,settings FROM grant_profiles ORDER BY subscriber")
    output = []
    for row in rows:
        settings = json.loads(row["settings"])
        if active_only and not settings["active"]:
            continue
        if topic and topic not in settings["topics"]:
            continue
        output.append({"subscriber": row["subscriber"], "version": row["version"], "active": settings["active"],
                       "cadence": settings["cadence"], "topics": settings["topics"]})
    return {"subscriptions": output}


def compare(db, data):
    profile = read(db, data)
    proposed = data.get("proposed")
    if not isinstance(proposed, dict):
        raise ValueError("Proposed profile must be an object")
    amended = preference({**profile, **proposed})
    moment = notices.now_value(data)
    grants = notices.current(db, moment)
    previous = {row["grant"] for row in grants if profile["active"] and not eligibility(profile, row, moment)}
    next_set = {row["grant"] for row in grants if amended["active"] and not eligibility(amended, row, moment)}
    return {"subscriber": profile["subscriber"], "version": profile["version"], "gained": sorted(next_set - previous),
            "lost": sorted(previous - next_set), "retained": sorted(previous & next_set)}


def audience(db, record, moment):
    raw = db.execute("SELECT subscriber,version,settings FROM grant_profiles ORDER BY subscriber")
    for row in raw:
        profile = json.loads(row["settings"])
        if profile["active"] and not eligibility(profile, record, moment):
            yield {"subscriber": row["subscriber"], "version": row["version"], "cadence": profile["cadence"]}
