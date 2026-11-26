"""Compatibility import path for the inspection dispatch feature."""

from domain.inspection_queue import *  # noqa: F403
from domain.inspection_queue import (  # noqa: F401
    InspectionBoard,
    InspectionDispatch,
    InspectionDispatcher,
    InspectionQueue,
    InspectionScheduler,
    ratio_for,
)
from domain.inspection_dispatch_service import *  # noqa: F403
from domain.inspection_dispatch_service import (  # noqa: F401
    claim_committed,
    claim_next,
    get_board,
    rank_candidates,
    record_score,
)
