"""Rank newly eligible grants and reconcile changes to previously delivered grants."""
from collections import Counter
from datetime import timedelta

from . import notices, profiles


DETAIL_FIELDS = ("title", "description", "region", "topics", "deadline", "max_amount", "applicants")


def opportunity(record):
    return {name: record[name] for name in DETAIL_FIELDS}


def source(record):
    return {field: record[field] for field in ("grant", "version", "effective", "publisher", "checksum")}


def score(record, profile, as_of):
    topics = set(record["topics"])
    core = sorted(topics & set(profile["topics"]))
    priority = sorted(topics & set(profile["priority_topics"]))
    age = notices.timestamp(record["deadline"], "deadline") - notices.timestamp(as_of, "as_of")
    points = len(core) * 5 + len(priority) * 7
    nearby = record["region"] in profile["regions"]
    if nearby:
        points += 4
    soon = age <= timedelta(days=7)
    if soon:
        points += 3
    return {"points": points, "matched_topics": core, "priority_topics": priority, "local": nearby, "due_within_week": soon}


def discovery(record, profile, as_of):
    return {"kind": "new", **source(record), "opportunity": opportunity(record),
            "ranking": score(record, profile, as_of)}


def change(record, old, profile, as_of):
    if old["version"] >= record["version"] or old["kind"] == "withdrawal":
        return None
    base = {"previous_version": old["version"], **source(record)}
    if record["state"] == "withdrawn":
        return {"kind": "withdrawal", **base, "reason": record["reason"]}
    facts = opportunity(record)
    before = old.get("opportunity", {})
    moved = [name for name in DETAIL_FIELDS if before.get(name) != facts[name]]
    barriers = profiles.eligibility(profile, record, as_of)
    display = {field: facts[field] for field in ("title", "region", "deadline", "max_amount")}
    return {"kind": "correction", **base, "changed_fields": moved,
            "eligible_now": not barriers, "eligibility_flags": barriers, "opportunity": facts,
            "summary": display}


def sort_key(item):
    view = item["opportunity"]
    return (-item["ranking"]["points"], view["deadline"], item["grant"])


def deadline_sort_key(item):
    """Deadline-first ordering: soonest closing opportunity, then identifier."""
    view = item["opportunity"]
    return (view["deadline"], item["grant"])


def board_sort_key(board):
    """Sort key used by the two trial boards and the winning normal digest."""
    if board == "deadline":
        return deadline_sort_key
    return sort_key


def changes_key(item):
    return (0 if item["kind"] == "withdrawal" else 1, item["effective"], item["grant"])


def collect_new(records, profile, seen, as_of):
    """Split current editions into corrections and eligible fresh discoveries.

    Returns ``(fresh, corrections, rejected)`` where ``fresh`` is ordered by the
    existing ranking and ``rejected`` is a ``Counter`` of exclusion reasons.
    The trial comparison reuses this exact eligibility and universe so both
    boards rank the same set of qualified new announcements.
    """
    rejected = Counter()
    corrections = []
    fresh = []
    for record in records:
        previous = seen.get(record["grant"])
        if previous:
            item = change(record, previous, profile, as_of)
            if item:
                corrections.append(item)
            else:
                rejected["already-delivered"] += 1
            continue
        barriers = profiles.eligibility(profile, record, as_of)
        if barriers:
            rejected.update(barriers)
            continue
        fresh.append(discovery(record, profile, as_of))
    fresh.sort(key=sort_key)
    corrections.sort(key=changes_key)
    return fresh, corrections, rejected


def plan(records, profile, seen, as_of, allow_new=True, new_sort=None):
    fresh, corrections, rejected = collect_new(records, profile, seen, as_of)
    if new_sort is not None:
        fresh.sort(key=new_sort)
    limited = fresh[:profile["max_items"]] if allow_new else []
    return {"items": corrections + limited, "not_selected": len(fresh) - len(limited),
            "eligible_new": len(fresh), "corrections": sum(row["kind"] == "correction" for row in corrections),
            "withdrawals": sum(row["kind"] == "withdrawal" for row in corrections),
            "excluded": dict(sorted(rejected.items()))}


def explanations(records, profile, seen, as_of):
    rows = []
    for record in records:
        previous = seen.get(record["grant"])
        if previous:
            event = change(record, previous, profile, as_of)
            rows.append({"grant": record["grant"], "version": record["version"],
                         "state": event["kind"] if event else "delivered", "previous_version": previous["version"]})
            continue
        flags = profiles.eligibility(profile, record, as_of)
        if flags:
            rows.append({"grant": record["grant"], "version": record["version"], "state": "excluded", "flags": flags})
        else:
            rows.append({"grant": record["grant"], "version": record["version"], "state": "eligible",
                         "ranking": score(record, profile, as_of)})
    return rows


def stats(items):
    counts = Counter(item["kind"] for item in items)
    newest_version = {}
    for item in items:
        name = item["grant"]
        newest_version[name] = max(newest_version.get(name, 0), item["version"])
    return {"new": counts["new"], "corrections": counts["correction"],
            "withdrawals": counts["withdrawal"], "latest_versions": newest_version}


def load_distribution(items):
    grants_by_topic = Counter()
    grants_by_region = Counter()
    for event in items:
        if event["kind"] == "withdrawal":
            continue
        snapshot = event["opportunity"]
        grants_by_topic.update(snapshot["topics"])
        grants_by_region[snapshot["region"]] += 1
    return {"topics": dict(sorted(grants_by_topic.items())), "regions": dict(sorted(grants_by_region.items()))}


def live_item(entry, grant, profile, as_of):
    if grant is None or entry["version"] > grant["version"]:
        return None
    if grant["state"] == "withdrawn":
        return {"kind": "withdrawal", **source(grant), "reason": grant["reason"]}
    if grant["deadline"] <= as_of:
        return None
    if grant["version"] > entry["version"]:
        return change(grant, entry, profile, as_of)
    return entry


def audit_item(entry, current, as_of):
    if current is None:
        state = "unpublished"
    elif current["state"] == "withdrawn":
        state = "withdrawn"
    elif current["deadline"] <= as_of:
        state = "closed"
    else:
        state = "current" if current["version"] == entry["version"] else "superseded"
    return {"grant": entry["grant"], "delivered_version": entry["version"],
            "current_version": current["version"] if current else None, "state": state}
