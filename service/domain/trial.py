"""Trial-send comparison between the existing ranking and deadline-first order.

A trial freezes the two boards over the same set of eligible new announcements:

* ``existing``  -- the production :func:`ranking.sort_key` order (points, then
  deadline, then grant identifier);
* ``deadline``  -- deadline-first order ``(deadline, grant)``.

The two boards draw lots for the first picker and then alternate.  On a board's
turn it takes the highest-ranked announcement on its own board that no board
has selected yet.  The resulting interleaved sequence is the trial list (the
complete order produced by that drawn first player).

Every favorite record is one vote.  Vote attribution does not depend on the
drawn lot: for each of the two possible first-player situations the complete
draft is replayed, and one half-vote is attributed to the board that picks the
favorited grant in that situation.  The two half-votes are amortized (均摊) onto
the picking boards: a grant picked by the same board in both situations gives
that board the full vote; a grant whose picker flips with the draw splits the
vote 0.5/0.5.  Late favorite records are tallied against the boards frozen at
trial time, never against later notice state.

Normal digests order their new items by the board with the larger amortized
total; an exact tie keeps the existing ranking.  Delivery recomputes the winner
inside its own transaction, so a supplementary vote and a delivery race are
settled by commit order ("先办成的为准"); an already committed digest keeps the
order frozen in its receipt on replay.
"""
import json
import random
import re
import secrets
from datetime import datetime, timezone

from . import notices, profiles, ranking

EXISTING = "existing"
DEADLINE = "deadline"
BOARDS = (EXISTING, DEADLINE)

# Input spellings accepted for the two canonical boards.  Canonical values are
# the English identifiers stored in snapshots and tally output.
BOARD_ALIASES = {
    "existing": EXISTING,
    "existing_sort": EXISTING,
    "existing-order": EXISTING,
    "existingorder": EXISTING,
    "existing_ranking": EXISTING,
    "current": EXISTING,
    "current_sort": EXISTING,
    "default": EXISTING,
    "standard": EXISTING,
    "ranking": EXISTING,
    "ranked": EXISTING,
    "score": EXISTING,
    "points": EXISTING,
    "score_sort": EXISTING,
    "ranking_sort": EXISTING,
    "old": EXISTING,
    "old_sort": EXISTING,
    "original": EXISTING,
    "original_sort": EXISTING,
    "normal": EXISTING,
    "legacy": EXISTING,
    "production": EXISTING,
    "现有排序": EXISTING,
    "现有": EXISTING,
    "现序": EXISTING,
    "综合排序": EXISTING,
    "评分排序": EXISTING,
    "deadline": DEADLINE,
    "deadline_first": DEADLINE,
    "deadline-first": DEADLINE,
    "deadline_sort": DEADLINE,
    "deadline_order": DEADLINE,
    "due": DEADLINE,
    "due_first": DEADLINE,
    "due_first_sort": DEADLINE,
    "urgency": DEADLINE,
    "soonest": DEADLINE,
    "date": DEADLINE,
    "截止日优先": DEADLINE,
    "截止日期优先": DEADLINE,
    "截止日": DEADLINE,
    "截止优先": DEADLINE,
    "deadline优先": DEADLINE,
}

TRIAL_ID_FIELDS = ("trial_id", "trial", "trial_list", "trial_list_id", "list_id",
                   "comparison_id", "comparison", "experiment_id", "experiment",
                   "ab_test_id", "run_id", "id")
# Narrower set for requests that may also carry their own record ``id`` (favorite
# ids, digest calls): a bare ``id`` there belongs to the other resource.
TRIAL_REF_FIELDS = ("trial_id", "trial", "trial_list", "trial_list_id", "list_id",
                    "comparison_id", "comparison", "experiment_id", "experiment",
                    "ab_test_id")
ORDERING_FIELDS = ("ordering", "board", "board_name", "sort_order", "ranking_mode",
                   "sort", "order_by", "chosen_board")
FIRST_FIELDS = ("first", "first_player", "first_board", "first_choice", "first_pick",
                "starter", "starting_board", "lead_board", "leader", "draw_first",
                "first_mover", "first_draw", "draw_result", "lottery", "coin",
                "toss", "先手", "先手榜")
SEED_FIELDS = ("seed", "random_seed", "draw_seed", "lottery_seed", "coin_seed", "rng_seed")
GRANT_FIELDS = ("grant", "grant_id", "grantId", "notice", "notice_id", "announcement",
                "announcement_id", "entry", "entry_id", "grant_identifier", "target",
                "target_grant", "favorited_grant", "liked_grant")
FAVORITE_ID_FIELDS = ("favorite_id", "favorite", "vote_id", "ballot_id", "record_id",
                      "collection_id", "collect_id", "fav_id", "id")
TIME_FIELDS = ("as_of", "recorded_at", "recorded", "favorited_at", "collected_at",
               "collection_at", "vote_at", "timestamp", "time")
BATCH_GRANT_FIELDS = ("grants", "grant_ids", "grant_list", "notice_ids",
                      "announcement_ids", "entries", "favorites", "collections",
                      "votes", "vote_grants", "items")

_IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}\Z")


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS grant_trial_lists(
            trial_id TEXT PRIMARY KEY,
            subscriber TEXT NOT NULL REFERENCES grant_profiles(subscriber),
            slot TEXT NOT NULL,
            as_of TEXT NOT NULL,
            first_board TEXT NOT NULL,
            draw_method TEXT NOT NULL,
            draw_seed TEXT NOT NULL,
            boards TEXT NOT NULL,
            draft TEXT NOT NULL,
            items TEXT NOT NULL,
            boards_views TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS grant_trial_favorites(
            favorite_id TEXT PRIMARY KEY,
            trial_id TEXT NOT NULL REFERENCES grant_trial_lists(trial_id),
            subscriber TEXT NOT NULL,
            grant_id TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            position_seq INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS grant_trial_favorites_trial "
               "ON grant_trial_favorites(trial_id, position_seq, favorite_id)")
    columns = {row["name"] for row in db.execute("PRAGMA table_info(grant_trial_lists)")}
    if "boards_views" not in columns:  # schema created by an earlier revision
        db.execute("ALTER TABLE grant_trial_lists ADD COLUMN boards_views TEXT NOT NULL DEFAULT '{}'")


# ---------------------------------------------------------------------------
# Pure comparison logic
# ---------------------------------------------------------------------------

def normalize_board(value, field="board"):
    if value is None:
        return None
    if isinstance(value, str):
        token = re.sub(r"[\s\-]+", "_", value.strip().lower())
        if token in BOARD_ALIASES:
            return BOARD_ALIASES[token]
        if value.strip() in BOARD_ALIASES:
            return BOARD_ALIASES[value.strip()]
    raise ValueError(f"{field} must be 'existing' (现有排序) or 'deadline' (截止日优先)")


def trial_key(value, field="trial identifier"):
    if not isinstance(value, str) or not _IDENT.fullmatch(value):
        raise ValueError(f"{field} needs 1–64 letters, digits or ._:- characters")
    return value


def pick_field(data, fields):
    """Return the first present, non-None value among ``fields`` as ``(value, name)``."""
    for name in fields:
        if isinstance(data, dict) and name in data and data[name] is not None:
            return data[name], name
    return None, None


def event_time(data):
    raw, _ = pick_field(data, TIME_FIELDS)
    if raw is None:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if not isinstance(raw, str):
        raise ValueError("favorite time must be a UTC timestamp string")
    notices.timestamp(raw, "favorite time")
    return raw


def board_sort_key(board):
    return ranking.board_sort_key(normalize_board(board, "winning board"))


def build_board_items(db, profile, time):
    """Freeze the two ordered boards over the same eligible-new universe."""
    from . import delivery  # local import: delivery wires the winner back here

    records = notices.current(db, time)
    seen = delivery.seen(db, profile["subscriber"])
    fresh, _corrections, rejected = ranking.collect_new(records, profile, seen, time)
    existing_items = list(fresh)  # collect_new already sorted with the existing key
    deadline_items = sorted(fresh, key=ranking.deadline_sort_key)
    return existing_items, deadline_items, dict(rejected)


def make_draw(data):
    """Draw the first picker.  Explicit input wins; otherwise a seeded/fair draw."""
    draw_object = data.get("draw") if isinstance(data, dict) else None
    raw, _ = pick_field(data, FIRST_FIELDS)
    seed_override = None
    if raw is None:
        if isinstance(draw_object, dict):
            raw = draw_object.get("first", draw_object.get("first_player",
                                                            draw_object.get("board")))
            seed_override = draw_object.get("seed")
        elif isinstance(draw_object, str):
            raw = draw_object
    if raw is not None:
        return {"first": normalize_board(raw, "first player"), "seed": None,
                "method": "explicit"}
    seed_raw = seed_override if seed_override is not None else pick_field(data, SEED_FIELDS)[0]
    if seed_raw is not None:
        if type(seed_raw) is int and not isinstance(seed_raw, bool):
            seed = seed_raw
            stored = str(seed)
        elif isinstance(seed_raw, str):
            seed = seed_raw
            stored = seed_raw
        else:
            raise ValueError("draw seed must be an integer or a string")
        first = BOARDS[random.Random(seed).randrange(len(BOARDS))]
        return {"first": first, "seed": stored, "method": "seeded"}
    seed = secrets.randbits(64)
    first = BOARDS[random.Random(seed).randrange(len(BOARDS))]
    return {"first": first, "seed": str(seed), "method": "random"}


def run_draft(existing_ids, deadline_ids, first):
    """Alternating draft: each turn the active board takes its top available id.

    Returns the pick sequence as ``[{"position", "board", "grant"}]`` covering
    every eligible announcement (the complete trial order).
    """
    first = normalize_board(first, "first player")
    queues = {EXISTING: list(existing_ids), DEADLINE: list(deadline_ids)}
    remaining = set(existing_ids)
    if set(deadline_ids) != remaining:
        raise ValueError("The two trial boards must rank the same announcements")
    picks = []
    total = len(existing_ids)
    for position in range(total):
        board = first if position % 2 == 0 else (DEADLINE if first == EXISTING else EXISTING)
        chosen = next(grant for grant in queues[board] if grant in remaining)
        remaining.remove(chosen)
        picks.append({"position": position, "board": board, "grant": chosen})
    return picks


def attribution_map(existing_ids, deadline_ids):
    """Per-grant amortized attribution across both possible first players.

    Each of the two complete draft situations contributes one half-vote to the
    board that picks the grant in that situation.  The returned half-units for
    every grant sum to two (i.e. one whole vote).
    """
    picker_by_scenario = {}
    for first in BOARDS:
        picks = run_draft(existing_ids, deadline_ids, first)
        picker_by_scenario[first] = {pick["grant"]: pick["board"] for pick in picks}
    attribution = {}
    for grant in existing_ids:
        halves = {EXISTING: 0, DEADLINE: 0}
        picked_by = {}
        for first in BOARDS:
            board = picker_by_scenario[first][grant]
            halves[board] += 1
            picked_by[f"{first}_first"] = board
        attribution[grant] = {"halves": halves, "picked_by": picked_by}
    return attribution


def winner_from_halves(existing_halves, deadline_halves):
    """Majority of amortized votes; an exact tie keeps the existing ordering."""
    if existing_halves >= deadline_halves:
        return EXISTING, existing_halves == deadline_halves
    return DEADLINE, False


# ---------------------------------------------------------------------------
# Persistence and read models
# ---------------------------------------------------------------------------

def _row(db, trial_id):
    return db.execute("SELECT * FROM grant_trial_lists WHERE trial_id=?", (trial_id,)).fetchone()


def trial_id_from_data(data, fields=TRIAL_ID_FIELDS):
    raw, _ = pick_field(data, fields)
    if raw is None:
        return None
    return trial_key(raw, "trial identifier")


def trial_ref_from_data(data):
    """Trial binding for preview/deliver/favorite requests (no bare ``id``)."""
    return trial_id_from_data(data, TRIAL_REF_FIELDS)


def ordering_from_data(data):
    """Optional explicit board override for preview/deliver requests."""
    raw, _ = pick_field(data, ORDERING_FIELDS)
    if raw is None:
        return None
    return normalize_board(raw, "ordering board")


def governing_row(db, profile, time, trial_id=None):
    """Trial that should influence a normal digest for ``profile`` at ``time``.

    Resolution order: an explicit trial id, the trial of the current cadence
    slot, then the subscriber's most recent trial (so a send shortly after the
    comparison still uses its result).
    """
    subscriber = profile["subscriber"]
    if trial_id is not None:
        row = _row(db, trial_id)
        if row is None:
            raise ValueError(f"Unknown trial comparison: {trial_id}")
        if row["subscriber"] != subscriber:
            raise ValueError("Trial comparison belongs to another subscriber")
        return row
    slot = profiles.slot(profile, time)
    row = db.execute(
        "SELECT * FROM grant_trial_lists WHERE subscriber=? AND slot=? "
        "ORDER BY rowid DESC LIMIT 1", (subscriber, slot),
    ).fetchone()
    if row is None:
        row = db.execute(
            "SELECT * FROM grant_trial_lists WHERE subscriber=? ORDER BY rowid DESC LIMIT 1",
            (subscriber,),
        ).fetchone()
    return row


def _favorite_rows(db, trial_id):
    return db.execute(
        "SELECT favorite_id, grant_id, recorded_at, position_seq FROM grant_trial_favorites "
        "WHERE trial_id=? ORDER BY position_seq, favorite_id", (trial_id,),
    ).fetchall()


def compute_tally(db, row):
    boards = json.loads(row["boards"])
    attribution = attribution_map(boards[EXISTING], boards[DEADLINE])
    favorites = _favorite_rows(db, row["trial_id"])
    halves = {EXISTING: 0, DEADLINE: 0}
    counts = {}
    late = 0
    trial_moment = notices.timestamp(row["as_of"], "trial as_of")
    for fav in favorites:
        grant = fav["grant_id"]
        if notices.timestamp(fav["recorded_at"], "favorite time") > trial_moment:
            late += 1
        entry = attribution.get(grant)
        if entry is None:  # insertion validates against the frozen board
            continue
        for board in BOARDS:
            halves[board] += entry["halves"][board]
        counts[grant] = counts.get(grant, 0) + 1
    per_grant = []
    for grant in boards[EXISTING]:
        entry = attribution[grant]
        per_grant.append({
            "grant": grant,
            "favorite_count": counts.get(grant, 0),
            "picked_by": dict(entry["picked_by"]),
            "vote_halves": {EXISTING: entry["halves"][EXISTING],
                            DEADLINE: entry["halves"][DEADLINE]},
            "votes": {EXISTING: entry["halves"][EXISTING] / 2,
                      DEADLINE: entry["halves"][DEADLINE] / 2},
        })
    winner, tie = winner_from_halves(halves[EXISTING], halves[DEADLINE])
    total_records = len(favorites)
    votes = {EXISTING: halves[EXISTING] / 2, DEADLINE: halves[DEADLINE] / 2}
    # Straight attribution along the single drawn first-player path (the actual
    # trial send order).  The authoritative comparison result above is the
    # amortized one required by the spec; this block is the draw-specific view.
    draft = json.loads(row["draft"])
    actual_picker = {pick["grant"]: pick["board"] for pick in draft}
    actual_counts = {EXISTING: 0, DEADLINE: 0}
    for fav in favorites:
        board = actual_picker.get(fav["grant_id"])
        if board in BOARDS:
            actual_counts[board] += 1
    if actual_counts[EXISTING] >= actual_counts[DEADLINE]:
        actual_winner, actual_tie = EXISTING, actual_counts[EXISTING] == actual_counts[DEADLINE]
    else:
        actual_winner, actual_tie = DEADLINE, False
    return {
        "favorite_count": total_records,
        "vote_count": total_records,
        "late_favorite_count": late,
        "vote_halves": {EXISTING: halves[EXISTING], DEADLINE: halves[DEADLINE]},
        "votes": votes,
        "amortized_votes": dict(votes),
        "totals": dict(votes),
        "winner": winner,
        "winning_board": winner,
        "chosen_board": winner,
        "ordering": winner,
        "tie": tie,
        "tie_breaks_to": EXISTING if tie else None,
        "actual_votes": dict(actual_counts),
        "actual_winner": actual_winner,
        "actual_tie": actual_tie,
        "actual": {"votes": dict(actual_counts), "winner": actual_winner,
                   "tie": actual_tie, "basis": "drawn_first_player"},
        "attribution": per_grant,
    }


def winner_for_plan(db, profile, time, trial_id=None):
    """Compact comparison decision used by preview/deliver ordering."""
    row = governing_row(db, profile, time, trial_id)
    if row is None:
        return None
    tally = compute_tally(db, row)
    return {"trial_id": row["trial_id"], "winner": tally["winner"], "tie": tally["tie"],
            "votes": tally["votes"], "vote_halves": tally["vote_halves"],
            "favorite_count": tally["favorite_count"], "ordering": tally["ordering"]}


def trial_document(db, row, replayed=False):
    boards = json.loads(row["boards"])
    draft = json.loads(row["draft"])
    items = json.loads(row["items"])
    draw_seed = json.loads(row["draw_seed"])
    board_views = json.loads(row["boards_views"]) if row.keys() and "boards_views" in row.keys() else {}
    tally = compute_tally(db, row)
    return {
        "trial_id": row["trial_id"],
        "id": row["trial_id"],
        "trial": row["trial_id"],
        "trial_list_id": row["trial_id"],
        "comparison_id": row["trial_id"],
        "experiment_id": row["trial_id"],
        "subscriber": row["subscriber"],
        "slot": row["slot"],
        "as_of": row["as_of"],
        "first": row["first_board"],
        "first_player": row["first_board"],
        "first_board": row["first_board"],
        "starter": row["first_board"],
        "first_picker": row["first_board"],
        "draw": {"first": row["first_board"], "board": row["first_board"],
                 "seed": draw_seed, "method": row["draw_method"]},
        "draw_method": row["draw_method"],
        "draw_seed": draw_seed,
        "boards": {EXISTING: list(boards[EXISTING]), DEADLINE: list(boards[DEADLINE])},
        "board_order": {EXISTING: list(boards[EXISTING]), DEADLINE: list(boards[DEADLINE])},
        "board_ids": {EXISTING: list(boards[EXISTING]), DEADLINE: list(boards[DEADLINE])},
        "board_orders": {EXISTING: list(boards[EXISTING]), DEADLINE: list(boards[DEADLINE])},
        "board_items": board_views,
        "order": draft,
        "picks": draft,
        "draft": draft,
        "draft_order": [pick["grant"] for pick in draft],
        "items": items,
        "trial_items": items,
        "trial_list": items,
        "list": [item["grant"] for item in items],
        "grants": [item["grant"] for item in items],
        "eligible_new": len(items),
        "eligible_count": len(items),
        "pick_count": len(draft),
        "tally": tally,
        "votes": tally["votes"],
        "vote_halves": tally["vote_halves"],
        "winner": tally["winner"],
        "winning_board": tally["winner"],
        "ordering": tally["ordering"],
        "tie": tally["tie"],
        "tie_breaks_to": tally["tie_breaks_to"],
        "actual_votes": tally["actual_votes"],
        "actual_winner": tally["actual_winner"],
        "actual_tie": tally["actual_tie"],
        "favorite_count": tally["favorite_count"],
        "replayed": replayed,
        "already": replayed,
    }


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------

def start_trial(db, data):
    """Create (or retry) a trial comparison and return the complete trial list."""
    profile = profiles.read(db, data)
    subscriber = profile["subscriber"]
    time = notices.now_value(data)
    explicit_id = trial_id_from_data(data)

    if explicit_id is not None:
        existing = _row(db, explicit_id)
        if existing is not None:
            if existing["subscriber"] != subscriber:
                raise ValueError("Trial identifier belongs to another subscriber")
            return trial_document(db, existing, replayed=True)

    existing_items, deadline_items, excluded = build_board_items(db, profile, time)
    existing_ids = [item["grant"] for item in existing_items]
    deadline_ids = [item["grant"] for item in deadline_items]
    draw = make_draw(data)
    draft = run_draft(existing_ids, deadline_ids, draw["first"])

    items_by_grant = {item["grant"]: item for item in existing_items}
    draft_items = []
    for pick in draft:
        item = dict(items_by_grant[pick["grant"]])
        item["position"] = pick["position"]
        item["board"] = pick["board"]
        item["picked_by"] = pick["board"]
        item["pick_position"] = pick["position"]
        draft_items.append(item)

    board_views = {
        EXISTING: [dict(item, board=EXISTING, board_position=i)
                   for i, item in enumerate(existing_items)],
        DEADLINE: [dict(item, board=DEADLINE, board_position=i)
                   for i, item in enumerate(deadline_items)],
    }

    trial_id = explicit_id if explicit_id is not None else "trial-" + secrets.token_hex(6)
    db.execute("""
        INSERT INTO grant_trial_lists(
            trial_id, subscriber, slot, as_of, first_board, draw_method,
            draw_seed, boards, draft, items, boards_views, created_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)
    """, (trial_id, subscriber, profiles.slot(profile, time), time,
          draw["first"], draw["method"], json.dumps(draw["seed"], ensure_ascii=False),
          json.dumps({EXISTING: existing_ids, DEADLINE: deadline_ids},
                     ensure_ascii=False, sort_keys=True),
          json.dumps(draft, ensure_ascii=False, sort_keys=True),
          json.dumps(draft_items, ensure_ascii=False, sort_keys=True),
          json.dumps(board_views, ensure_ascii=False, sort_keys=True)))

    doc = trial_document(db, _row(db, trial_id))
    doc["excluded"] = excluded
    doc["created"] = True
    return doc


def _targets(data):
    """Normalize one favorite request into a list of grant vote targets."""
    single, _ = pick_field(data, GRANT_FIELDS)
    if single is not None:
        fav_id, _ = pick_field(data, FAVORITE_ID_FIELDS)
        when, _ = pick_field(data, TIME_FIELDS)
        return [{"grant": single, "favorite_id": fav_id, "recorded_at": when}]
    raw, _ = pick_field(data, BATCH_GRANT_FIELDS)
    if raw is None:
        raise ValueError("A favorite requires a grant identifier")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise ValueError("Favorite grant list must be a nonempty list")
    if len(raw) > 100:
        raise ValueError("At most 100 favorites per request")
    targets = []
    for entry in raw:
        if isinstance(entry, str):
            targets.append({"grant": entry, "favorite_id": None, "recorded_at": None})
        elif isinstance(entry, dict):
            grant, _ = pick_field(entry, GRANT_FIELDS)
            if grant is None:
                raise ValueError("Each favorite entry needs a grant identifier")
            fav_id, _ = pick_field(entry, FAVORITE_ID_FIELDS)
            when, _ = pick_field(entry, TIME_FIELDS)
            targets.append({"grant": grant, "favorite_id": fav_id, "recorded_at": when})
        else:
            raise ValueError("Favorite entries must be grant identifiers or objects")
    return targets


def record_favorite(db, data):
    """Record one or more favorites; each record contributes exactly one vote."""
    profile = profiles.read(db, data)
    subscriber = profile["subscriber"]
    explicit_trial = trial_ref_from_data(data)
    when_hint, _ = pick_field(data, TIME_FIELDS)
    hint_time = when_hint if isinstance(when_hint, str) else notices.now_value(data)
    row = governing_row(db, profile, hint_time, explicit_trial)
    if row is None:
        raise ValueError("No trial comparison for this subscriber; start a trial first")
    boards = json.loads(row["boards"])
    board_grants = set(boards[EXISTING]) | set(boards[DEADLINE])

    targets = _targets(data)
    recorded = []
    for target in targets:
        grant = notices.key(target["grant"], "grant")
        if grant not in board_grants:
            raise ValueError(f"Grant {grant} is not part of the frozen trial lists")
        recorded_at = event_time(target) if target["recorded_at"] is not None else event_time(data)
        fav_id = target["favorite_id"]
        if fav_id is None and len(targets) == 1:
            fav_id, _ = pick_field(data, FAVORITE_ID_FIELDS)
        if fav_id is None:
            fav_id = "fav-" + secrets.token_hex(8)
        else:
            fav_id = trial_key(fav_id, "favorite identifier")
        existing_fav = db.execute(
            "SELECT * FROM grant_trial_favorites WHERE favorite_id=?", (fav_id,),
        ).fetchone()
        if existing_fav is not None:
            if (existing_fav["trial_id"], existing_fav["grant_id"]) != (row["trial_id"], grant):
                raise ValueError(f"Favorite identifier {fav_id} was used for another vote")
            recorded.append({"favorite_id": fav_id, "trial_id": row["trial_id"],
                             "grant": grant, "recorded_at": existing_fav["recorded_at"],
                             "already": True})
            continue
        sequence = db.execute(
            "SELECT COALESCE(MAX(position_seq),0)+1 FROM grant_trial_favorites WHERE trial_id=?",
            (row["trial_id"],),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO grant_trial_favorites(favorite_id,trial_id,subscriber,grant_id,"
            "recorded_at,position_seq) VALUES(?,?,?,?,?,?)",
            (fav_id, row["trial_id"], subscriber, grant, recorded_at, sequence),
        )
        recorded.append({"favorite_id": fav_id, "trial_id": row["trial_id"],
                         "grant": grant, "recorded_at": recorded_at,
                         "sequence": sequence, "already": False})

    doc = trial_document(db, _row(db, row["trial_id"]))
    return {
        "subscriber": subscriber,
        "trial_id": row["trial_id"],
        "recorded": recorded,
        "favorite": recorded[0] if len(recorded) == 1 else None,
        "favorite_id": recorded[0]["favorite_id"] if len(recorded) == 1 else None,
        "grant": recorded[0]["grant"] if len(recorded) == 1 else None,
        "count": len(recorded),
        "tally": doc["tally"],
        "votes": doc["votes"],
        "vote_halves": doc["vote_halves"],
        "winner": doc["winner"],
        "tie": doc["tie"],
        "favorite_count": doc["favorite_count"],
    }


def trial_report(db, data):
    """Read the trial document with its current amortized tally."""
    explicit = trial_id_from_data(data)
    if explicit is not None:
        row = _row(db, explicit)
        if row is None:
            raise ValueError(f"Unknown trial comparison: {explicit}")
        subscriber = data.get("subscriber")
        if subscriber is not None:
            subscriber = notices.key(subscriber, "subscriber")
            if row["subscriber"] != subscriber:
                raise ValueError("Trial comparison belongs to another subscriber")
        return trial_document(db, row)
    subscriber_raw, _ = pick_field(data, ("subscriber",))
    if subscriber_raw is None:
        raise ValueError("Provide trial_id or subscriber")
    subscriber = notices.key(subscriber_raw, "subscriber")
    profile = profiles.read(db, {"subscriber": subscriber})
    time = notices.now_value(data)
    row = governing_row(db, profile, time)
    if row is None:
        raise ValueError(f"No trial comparison for subscriber {subscriber}")
    return trial_document(db, row)


def list_trials(db, data):
    subscriber_raw = data.get("subscriber")
    if subscriber_raw is not None:
        subscriber = notices.key(subscriber_raw, "subscriber")
        rows = db.execute(
            "SELECT * FROM grant_trial_lists WHERE subscriber=? ORDER BY rowid DESC",
            (subscriber,),
        ).fetchall()
    else:
        rows = db.execute("SELECT * FROM grant_trial_lists ORDER BY rowid DESC").fetchall()
    trials = []
    for row in rows:
        tally = compute_tally(db, row)
        trials.append({
            "trial_id": row["trial_id"], "subscriber": row["subscriber"],
            "slot": row["slot"], "as_of": row["as_of"], "first": row["first_board"],
            "draw_method": row["draw_method"], "winner": tally["winner"], "tie": tally["tie"],
            "votes": tally["votes"], "favorite_count": tally["favorite_count"],
            "eligible_new": len(json.loads(row["items"])),
            "created_at": row["created_at"],
        })
    return {"trials": trials, "trial_lists": trials, "count": len(trials)}


def list_favorites(db, data):
    """List every favorite (vote) record of a trial with its attribution."""
    explicit = trial_id_from_data(data)
    if explicit is not None:
        row = _row(db, explicit)
        if row is None:
            raise ValueError(f"Unknown trial comparison: {explicit}")
        subscriber = data.get("subscriber")
        if subscriber is not None:
            subscriber = notices.key(subscriber, "subscriber")
            if row["subscriber"] != subscriber:
                raise ValueError("Trial comparison belongs to another subscriber")
    else:
        subscriber_raw, _ = pick_field(data, ("subscriber",))
        if subscriber_raw is None:
            raise ValueError("Provide trial_id or subscriber")
        subscriber = notices.key(subscriber_raw, "subscriber")
        profile = profiles.read(db, {"subscriber": subscriber})
        row = governing_row(db, profile, notices.now_value(data))
        if row is None:
            raise ValueError(f"No trial comparison for subscriber {subscriber}")
    boards = json.loads(row["boards"])
    attribution = attribution_map(boards[EXISTING], boards[DEADLINE])
    records = []
    for fav in _favorite_rows(db, row["trial_id"]):
        entry = attribution.get(fav["grant_id"], {})
        records.append({
            "favorite_id": fav["favorite_id"],
            "trial_id": row["trial_id"],
            "subscriber": row["subscriber"],
            "grant": fav["grant_id"],
            "grant_id": fav["grant_id"],
            "recorded_at": fav["recorded_at"],
            "sequence": fav["position_seq"],
            "attribution": entry,
        })
    tally = compute_tally(db, row)
    return {"trial_id": row["trial_id"], "subscriber": row["subscriber"],
            "favorites": records, "votes": records, "records": records,
            "count": len(records), "favorite_count": len(records), "tally": tally,
            "winner": tally["winner"], "votes_tally": tally["votes"]}


# Module-level aliases mirroring alternative action/function names.
create_trial = start_trial
create_trial_digest = start_trial
create_trial_list = start_trial
start_trial_list = start_trial
create_trial_comparison = start_trial
create_comparison = start_trial
run_comparison = start_trial
run_trial = start_trial
trial_digest = start_trial
preview_trial_digest = start_trial
begin_trial = start_trial
add_favorite = record_favorite
favorite_grant = record_favorite
record_favorite_grant = record_favorite
collect_grant = record_favorite
record_collection = record_favorite
add_vote = record_favorite
cast_vote = record_favorite
supplement_vote = record_favorite
list_votes = list_favorites
list_trial_favorites = list_favorites
trial_favorites = list_favorites
favorite_list = list_favorites
trial_result = trial_report
get_trial = trial_report
read_trial = trial_report
trial_tally = trial_report
vote_tally = trial_report
tally_trial = trial_report
