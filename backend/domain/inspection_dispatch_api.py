from fastapi import APIRouter, Body, Depends, Header, Request

from core.auth import actor, allow
from core.audit import record
from core.db import transaction
from domain.inspection_dispatch_schemas import (
    ClaimInspectionRequest,
    PublishScoreRequest,
    RecordScoreRequest,
    ShiftRequest,
)
from domain.inspection_dispatch_service import (
    claim_committed,
    configure_shift,
    get_board,
    list_orders,
)
from domain.inspection_dispatch_service import record_score as store_score

router = APIRouter()


def _query_shift(request: Request):
    q = request.query_params
    return (q.get('shift') or q.get('shift_code') or q.get('shift_id')
            or q.get('class_code') or q.get('code'))


def _query_quota(request: Request):
    q = request.query_params
    return (q.get('quota') or q.get('slots') or q.get('capacity') or q.get('limit')
            or q.get('total') or q.get('total_slots'))


@router.get('/inspection_orders')
@router.get('/inspection_tickets')
@router.get('/inspection_dispatches')
@router.get('/inspection_tasks')
@router.get('/patrol_orders')
@router.get('/patrol_tickets')
@router.get('/inspections')
@router.get('/inspection_dispatch/orders')
def inspection_order_list(request: Request, user=Depends(actor)):
    with transaction() as conn:
        return list_orders(conn, _query_shift(request))


@router.get('/inspection_shifts')
@router.get('/inspection_orders/shifts')
@router.get('/inspections/shifts')
def inspection_shift_list(user=Depends(actor)):
    from sqlalchemy import select
    from domain.inspection_dispatch_model import inspection_shifts

    with transaction() as conn:
        rows = [dict(x) for x in conn.execute(select(inspection_shifts)).mappings()]
        return rows


@router.get('/inspection_board')
@router.get('/inspection_workbench')
@router.get('/workbench')
@router.get('/workbench/inspection')
@router.get('/workbench/inspections')
@router.get('/inspection')
@router.get('/inspection/board')
@router.get('/inspections/board')
@router.get('/inspection_dispatch/board')
@router.get('/inspection_orders/board')
@router.get('/inspection_orders/workbench')
@router.get('/inspection_tasks/board')
@router.get('/inspection_tickets/board')
@router.get('/inspection_dispatches/board')
@router.get('/patrol/board')
@router.get('/patrol_orders/board')
def inspection_board(request: Request, user=Depends(actor)):
    shift = _query_shift(request)
    quota = _query_quota(request)
    with transaction() as conn:
        return get_board(conn, shift=shift, quota=quota)


@router.get('/inspection_queue')
@router.get('/inspection/queue')
@router.get('/inspections/queue')
@router.get('/inspection_dispatch/queue')
@router.get('/inspection_board/ranking')
@router.get('/inspection_board/queue')
@router.get('/inspection_orders/ranking')
@router.get('/inspection_orders/rankings')
@router.get('/inspection_orders/rank')
@router.get('/inspection_orders/queue')
@router.get('/inspection_dispatch/ranking')
@router.get('/inspection_dispatch/queue')
@router.get('/patrol/ranking')
def inspection_ranking(request: Request, user=Depends(actor)):
    shift = _query_shift(request)
    quota = _query_quota(request)
    with transaction() as conn:
        return get_board(conn, shift=shift, quota=quota)['ranking']


@router.get('/inspection_board/tickets')
@router.get('/inspection_board/orders')
@router.get('/inspection_board/claimants')
def inspection_board_tickets(request: Request, user=Depends(actor)):
    shift = _query_shift(request)
    with transaction() as conn:
        board = get_board(conn, shift=shift, sync=False)
        if request.url.path.endswith('/claimants'):
            return board['claimants']
        return board['tickets']


@router.post('/inspection_shifts')
@router.post('/inspection/quota')
@router.post('/inspections/shifts')
@router.post('/inspection_dispatch/shifts')
@router.post('/inspection_orders/shifts')
@router.post('/inspection_orders/quota')
def create_or_update_shift(payload: ShiftRequest, user=Depends(actor)):
    allow(user, ('operator', 'reviewer'))
    with transaction() as conn:
        output = configure_shift(conn, payload)
        record(conn, user, 'inspection_shifts.configure')
        return output


@router.post('/inspection/scores')
@router.post('/inspection/score')
@router.post('/inspections/scores')
@router.post('/inspections/score')
@router.post('/inspection_dispatch/scores')
@router.post('/inspection_dispatch/score')
@router.post('/inspection_orders/scores')
@router.post('/inspection_orders/score')
@router.post('/inspection_orders/add-score')
@router.post('/inspection_orders/submit-score')
@router.post('/inspection_orders/record-score')
@router.post('/inspection_orders/record_score')
@router.post('/inspection_orders/enqueue')
@router.post('/patrol/scores')
def record_inspection_score(payload: RecordScoreRequest, user=Depends(actor)):
    allow(user, ('operator', 'reviewer'))
    with transaction() as conn:
        output = store_score(conn, payload)
        record(conn, user, 'inspection_scores.record')
        return output


@router.post('/inspection_orders/publish-score')
@router.post('/inspection_orders/publish_score')
@router.post('/inspection/publish-score')
def publish_inspection_score(payload: PublishScoreRequest, user=Depends(actor)):
    from domain.inspection_dispatch_service import publish_score

    allow(user, ('operator', 'reviewer'))
    with transaction() as conn:
        output = publish_score(conn, user, payload)
        record(conn, user, 'inspection_scores.publish')
        return output


def _claim(
    request: Request,
    payload: ClaimInspectionRequest | None = Body(default=None),
    user=Depends(actor),
    idempotency_key: str | None = Header(default=None, alias='Idempotency-Key'),
    x_idempotency_key: str | None = Header(default=None, alias='X-Idempotency-Key'),
    x_request_id: str | None = Header(default=None, alias='X-Request-ID'),
):
    allow(user, ('operator', 'reviewer'))
    key = idempotency_key or x_idempotency_key or x_request_id
    body = payload.model_dump(exclude_none=True) if payload is not None else {}
    # Query parameters are a convenience for empty-body POSTs; explicit JSON
    # fields still win.  claim_committed owns the transaction so its in-process
    # shift lock spans commit for concurrent threaded TestClient requests.
    data = {**dict(request.query_params), **body}
    return claim_committed(user, data, idempotency_key=key)


claim_prefixes = [
    '',
    '/inspection',
    '/inspections',
    '/inspection_orders',
    '/inspection_tickets',
    '/inspection_dispatches',
    '/inspection_dispatch',
    '/inspection_tasks',
    '/patrol',
    '/patrol_orders',
    '/patrol_tickets',
]
claim_actions = [
    'claim',
    'claim-next',
    'claim_next',
    'claim-inspection',
    'dispatch',
    'dispatch-next',
    'dispatch_next',
    'assign',
    'receive',
]
claim_paths = []
for prefix in claim_prefixes:
    for action in claim_actions:
        # A bare "/claim" is a useful top-level alias; bare "/claim-inspection"
        # and "/dispatch-inspection" are added explicitly below.
        claim_paths.append(f'{prefix}/{action}')
claim_paths.extend(['/claim-inspection', '/dispatch-inspection'])

for path in dict.fromkeys(claim_paths):
    router.add_api_route(
        path,
        _claim,
        methods=['POST'],
        response_model=None,
    )
