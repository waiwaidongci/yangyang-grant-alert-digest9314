"""Compatibility module name for the trial-send comparison feature.

The implementation lives in :mod:`service.domain.trial`; this module re-exports
its public entry points so either import path works.
"""
from .trial import (  # noqa: F401
    BOARDS,
    DEADLINE,
    EXISTING,
    attribution_map,
    board_sort_key,
    build_board_items,
    compute_tally,
    configure,
    list_trials,
    make_draw,
    normalize_board,
    record_favorite,
    run_draft,
    start_trial,
    trial_document,
    trial_report,
    winner_for_plan,
    winner_from_halves,
)

# Action-name aliases exposed as module-level callables.
create_trial = start_trial
create_trial_digest = start_trial
start_trial_digest = start_trial
run_trial = start_trial
trial_digest = start_trial
add_favorite = record_favorite
favorite_grant = record_favorite
collect_grant = record_favorite
add_vote = record_favorite
cast_vote = record_favorite
trial_result = trial_report
get_trial = trial_report
read_trial = trial_report
trial_tally = trial_report
vote_tally = trial_report
tally_trial = trial_report
