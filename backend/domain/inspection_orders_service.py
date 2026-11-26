from domain.inspection_dispatch_service import *  # noqa: F403
from domain.inspection_dispatch_service import (  # noqa: F401
    active_queue,
    best_per_bay,
    claim_committed,
    claim_from_queue,
    claim_next,
    claim_ticket,
    configure_shift,
    dispatch,
    dispatch_next,
    get_board,
    rank_candidates,
    record_score,
)


def claim_order(conn, user=None, data=None, **kwargs):
    return claim_next(conn, user, data, **kwargs)


def dispatch_order(conn, user=None, data=None, **kwargs):
    return claim_next(conn, user, data, **kwargs)
