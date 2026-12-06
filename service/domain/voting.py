"""Compatibility alias module for favorite voting / tallying."""
from .trial import (  # noqa: F401
    attribution_map,
    compute_tally,
    configure,
    list_trials,
    record_favorite,
    start_trial,
    trial_report,
    winner_from_halves,
)

add_favorite = record_favorite
favorite_grant = record_favorite
collect_grant = record_favorite
record_collection = record_favorite
add_vote = record_favorite
record_vote = record_favorite
cast_vote = record_favorite
supplement_vote = record_favorite
late_favorite = record_favorite
trial_tally = trial_report
vote_tally = trial_report
tally_trial = trial_report
