"""Version and publish fictional funding announcements with authoritative tombstones."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import re


KEY = re.compile(r"[a-z][a-z0-9-]{1,47}\Z")
UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")


def key(value, field):
    if not isinstance(value, str) or not KEY.fullmatch(value):
        raise ValueError(f"{field} must be a lowercase identifier")
    return value


def integer(value, field, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{field} needs an integer from {low} to {high}")
    return value


def text(value, field, maximum):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise ValueError(f"{field} needs 1 to {maximum} characters")
    return value.strip()


def keys(raw, field, maximum=12):
    if not isinstance(raw, list) or len(raw) > maximum:
        raise ValueError(f"{field} needs at most {maximum} identifiers")
    values = sorted(key(entry, field) for entry in raw)
    if len(values) != len(set(values)):
        raise ValueError(f"{field} cannot repeat")
    return values


def timestamp(raw, field):
    if not isinstance(raw, str) or not UTC.fullmatch(raw):
        raise ValueError(f"{field} must be an e.g. 2026-12-01T09:00:00Z UTC timestamp")
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def now_value(data):
    raw = data.get("as_of")
    if raw is None:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    timestamp(raw, "as_of")
    return raw


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS grant_editions(
            grant_id TEXT NOT NULL, version INTEGER NOT NULL, state TEXT NOT NULL,
            effective TEXT NOT NULL, publisher TEXT NOT NULL, checksum TEXT NOT NULL, content TEXT NOT NULL,
            PRIMARY KEY(grant_id,version)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS grant_editions_effective ON grant_editions(effective,grant_id,version)")


def identity(data):
    return key(data.get("grant"), "grant"), integer(data.get("version"), "version", 1, 100_000)


def opportunity(data):
    deadline = data.get("deadline")
    timestamp(deadline, "deadline")
    budget = integer(data.get("max_amount"), "maximum grant amount", 1, 100_000_000)
    topics = keys(data.get("topics", []), "topics")
    applicants = keys(data.get("applicants", []), "applicants")
    if not topics or not applicants:
        raise ValueError("Grant topics and applicant types must be explicit")
    return {"title": text(data.get("title"), "title", 140), "description": text(data.get("description"), "description", 500),
            "region": key(data.get("region"), "region"), "deadline": deadline, "max_amount": budget,
            "topics": topics, "applicants": applicants}


def publication(db, data, state):
    grant_id, version = identity(data)
    publisher = key(data.get("publisher"), "publisher")
    effective = data.get("effective")
    timestamp(effective, "effective")
    record = opportunity(data) if state == "active" else {"reason": text(data.get("reason"), "withdrawal reason", 240)}
    if state == "active" and record["deadline"] <= effective:
        raise ValueError("A grant must remain open after its effective time")
    encoded = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = sha256(json.dumps([state, effective, publisher, record], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    latest = db.execute("SELECT * FROM grant_editions WHERE grant_id=? ORDER BY version DESC LIMIT 1", (grant_id,)).fetchone()
    existing = db.execute("SELECT checksum FROM grant_editions WHERE grant_id=? AND version=?",
                          (grant_id, version)).fetchone()
    if existing:
        if existing["checksum"] != digest:
            raise ValueError("Existing editions are immutable")
        return {"grant": grant_id, "version": version, "state": state, "checksum": digest}
    if latest:
        if publisher != latest["publisher"] or version != latest["version"] + 1 or effective <= latest["effective"]:
            raise ValueError("Edition must keep publisher and advance version and effective time")
        if latest["state"] == "withdrawn":
            raise ValueError("A withdrawn announcement cannot reuse its grant identifier")
        if state == "withdrawn" and effective >= json.loads(latest["content"])["deadline"]:
            raise ValueError("Only a still-open grant can be withdrawn")
    elif version != 1 or state != "active":
        raise ValueError("Grant must begin with an active first edition")
    db.execute("INSERT INTO grant_editions VALUES(?,?,?,?,?,?,?)",
               (grant_id, version, state, effective, publisher, digest, encoded))
    return {"grant": grant_id, "version": version, "state": state, "checksum": digest}


def decode(row):
    result = dict(row)
    content = json.loads(result.pop("content"))
    result["grant"] = result.pop("grant_id")
    return {**result, **content}


def current(db, as_of, grant_id=None):
    rows = db.execute("""
        SELECT e.* FROM grant_editions e
        JOIN (SELECT grant_id,MAX(version) AS version FROM grant_editions
              WHERE effective<=? AND (? IS NULL OR grant_id=?) GROUP BY grant_id) head
        USING(grant_id,version) ORDER BY e.grant_id
    """, (as_of, grant_id, grant_id))
    return [decode(row) for row in rows]


def read_open(db, as_of, region=None):
    matches = []
    for row in current(db, as_of):
        if row["state"] == "active" and row["deadline"] > as_of and (region is None or region == row["region"]):
            matches.append(row)
    return sorted(matches, key=lambda row: (row["deadline"], row["grant"]))


def history(db, data):
    grant_id = key(data.get("grant"), "grant")
    return {"grant": grant_id, "editions": [decode(row) for row in db.execute(
        "SELECT * FROM grant_editions WHERE grant_id=? ORDER BY version", (grant_id,),
    )]}


def period(db, data):
    first, last = data.get("after"), now_value(data)
    timestamp(first, "after")
    if first >= last:
        raise ValueError("Start must precede the end of a publication window")
    maximum = integer(data.get("limit", 50), "limit", 1, 100)
    rows = db.execute("""
        SELECT * FROM grant_editions WHERE effective>? AND effective<=?
        ORDER BY effective,grant_id,version LIMIT ?
    """, (first, last, maximum + 1)).fetchall()
    return {"after": first, "as_of": last, "editions": [decode(row) for row in rows[:maximum]],
            "truncated": len(rows) > maximum}
