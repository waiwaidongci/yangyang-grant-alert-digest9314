"""Compatibility alias module for the two-board ordering comparison."""
from .trial import *  # noqa: F401,F403
from . import trial as _trial  # noqa: F401

# Explicit re-exports for callers that import specific names.
from .trial import (  # noqa: F401
    attribution_map,
    compute_tally,
    configure,
    list_trials,
    record_favorite,
    run_draft,
    start_trial,
    trial_report,
)

compare_orderings = start_trial
compare_ranking_modes = start_trial
compare_sorts = start_trial
compare_rankings = start_trial
record_vote = record_favorite
cast_vote = record_favorite
vote_tally = trial_report
tally_trial = trial_report
