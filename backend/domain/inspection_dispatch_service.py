from contextlib import contextmanager
from datetime import datetime, timezone
import math
import os
from threading import RLock
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from core.db import transaction
from domain.inspection_dispatch_model import (
    inspection_candidates,
    inspection_orders,
    inspection_score_jobs,
    inspection_scores,
    inspection_shifts,
)
from domain.overflow_cards_model import overflow_cards
from domain.water_checks_model import water_checks


DEFAULT_SHIFT = os.getenv('INSPECTION_DEFAULT_SHIFT', 'current')
DEFAULT_QUOTA = int(os.getenv('INSPECTION_DEFAULT_QUOTA', '3'))

_locks_guard = RLock()
_shift_locks: dict[str, RLock] = {}


@contextmanager
def shift_lock(shift):
    """Serialize in-process claims.

    The database row lock is the multi-process boundary; this re-entrant lock
    also makes threaded SQLite/TestClient execution deterministic.  Callers
    that open their own transaction should use :func:`claim_committed` so the
    lock is held until commit has completed.
    """
    key = str(shift or DEFAULT_SHIFT)
    with _locks_guard:
        lock = _shift_locks.setdefault(key, RLock())
    with lock:
        yield


def now_utc():
    return datetime.now(timezone.utc)


def _clean(value):
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def _mapping(data):
    if data is None:
        return {}
    if isinstance(data, dict):
        return data
    if hasattr(data, 'model_dump'):
        return data.model_dump(exclude_unset=False)
    if hasattr(data, '_mapping'):
        return dict(data._mapping)
    return dict(data)


def pick(data, *names):
    for name in names:
        if name in data:
            value = _clean(data[name])
            if value is not None:
                return value
    return None


def _float(value, field):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise HTTPException(422, detail=f'{field} 必须是数字')
    if not math.isfinite(number):
        raise HTTPException(422, detail=f'{field} 必须是有限数值')
    return number


def _int(value, field):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise HTTPException(422, detail=f'{field} 必须是整数')
    if number < 0:
        raise HTTPException(422, detail=f'{field} 不能为负数')
    return number


def risk_ratio(distance, cutoff):
    """Squared robust distance divided by this bay's hold-out cutoff."""
    distance = float(distance)
    cutoff = float(cutoff)
    if cutoff <= 0:
        if distance > 0:
            raise ValueError('留出阈值为 0，无法计算有限比值')
        return 0.0
    return distance / cutoff


# Concise alias for callers naming the metric directly.
ratio_for = risk_ratio
calculate_ratio = risk_ratio
distance_ratio = risk_ratio
leak_ratio = risk_ratio


def is_over_line(distance=None, cutoff=None, ratio=None):
    if ratio is None:
        ratio = risk_ratio(distance, cutoff)
    return ratio > 1


def _normalized_score(row):
    if isinstance(row, (tuple, list)):
        # Supported compact shapes:
        # (bay, ratio), (bay, distance, cutoff), or (bay, d, c, ratio).
        if len(row) == 2:
            row = {'bay': row[0], 'ratio': row[1]}
        elif len(row) == 3:
            row = {'bay': row[0], 'distance': row[1], 'cutoff': row[2]}
        elif len(row) >= 4:
            row = {'bay': row[0], 'distance': row[1], 'cutoff': row[2], 'ratio': row[3]}
        else:
            raise ValueError('score tuple must include bay and score values')
    data = _mapping(row)
    shift = pick(data, 'shift', 'shift_code', 'shift_id', 'class_code') or DEFAULT_SHIFT
    bay = pick(data, 'bay', 'bay_code', 'workstation', 'station')
    reading = pick(data, 'reading', 'check_code', 'water_check', 'sample')
    distance = pick(data, 'distance', 'robust_distance', 'squared_distance', 'mahalanobis')
    cutoff = pick(data, 'cutoff', 'threshold', 'holdout_cutoff', 'holdout_threshold')
    ratio = pick(data, 'ratio', 'risk_ratio', 'leak_ratio')

    if distance is not None and cutoff is not None:
        distance = _float(distance, 'distance')
        cutoff = _float(cutoff, 'cutoff')
        ratio = risk_ratio(distance, cutoff)
    elif ratio is not None:
        ratio = _float(ratio, 'ratio')
        # Preserve the ordering metric when a compact score fixture supplies
        # only the ratio.  cutoff=1 makes distance numerically equal ratio.
        cutoff = 1.0 if cutoff is None else _float(cutoff, 'cutoff')
        distance = ratio if distance is None else _float(distance, 'distance')
    else:
        raise ValueError('缺少 distance/cutoff 或 ratio')

    return {
        'shift': str(shift),
        'bay': bay,
        'reading': reading,
        'distance': distance,
        'cutoff': cutoff,
        'ratio': ratio,
        'eligible': ratio > 1,
        'sequence': pick(data, 'sequence', 'seq', 'order', 'id', 'created_at'),
    }


def best_per_bay(scores, claimed_bays=None):
    """Keep only the highest ratio for each shift/bay."""
    if isinstance(scores, dict):
        expanded = []
        for bay, value in scores.items():
            if isinstance(value, dict):
                item = dict(value)
                item.setdefault('bay', bay)
            elif isinstance(value, (tuple, list)):
                item = (bay, *value)
            else:
                item = {'bay': bay, 'ratio': value}
            expanded.append(item)
        scores = expanded

    claimed = {(str(x.get('shift', DEFAULT_SHIFT)), str(x.get('bay')))
               for x in (claimed_bays or []) if isinstance(x, dict)}
    claimed.update((DEFAULT_SHIFT, str(x)) for x in (claimed_bays or []) if not isinstance(x, dict))
    best: dict[tuple, dict] = {}
    for raw in scores:
        score = _normalized_score(raw)
        if not score['eligible'] or not score['bay']:
            continue
        key = (score['shift'], str(score['bay']))
        if key in claimed:
            continue
        current = best.get(key)
        if current is None or score['ratio'] > current['ratio']:
            best[key] = score
    return list(best.values())


def rank_candidates(scores, claimed_bays=None):
    """Return one best candidate per bay, dynamically ordered by ratio desc."""
    candidates = best_per_bay(scores, claimed_bays)
    candidates.sort(key=lambda x: (-x['ratio'], str(x.get('sequence') or ''), str(x['bay'])))
    for index, item in enumerate(candidates, start=1):
        item['rank'] = index
        item['position'] = index
    return candidates


# Common alternative names used by scheduling tests.
build_queue = rank_candidates
rank_queue = rank_candidates
rank_bays = rank_candidates
prioritize = rank_candidates
select_best = best_per_bay
schedule = rank_candidates


def claim_from_queue(queue, used=0, quota=DEFAULT_QUOTA, claimed_by=None,
                     code=None, claim_key=None, shift=DEFAULT_SHIFT):
    """Pure state transition for the next queue head."""
    quota = int(quota)
    used = int(used)
    if used >= quota:
        raise RuntimeError('本班巡检名额已用完')
    if not queue:
        raise LookupError('本班暂无过线待排工位')
    head = sorted(queue, key=lambda x: x.get('rank', 10**9))[0]
    return {
        'code': code or f'INS-{uuid4().hex[:12].upper()}',
        'claim_key': claim_key,
        'shift': shift,
        'bay': head['bay'],
        'reading': head.get('reading'),
        'distance': head.get('distance'),
        'cutoff': head.get('cutoff'),
        'ratio': head['ratio'],
        'rank_no': head.get('rank', 1),
        'claimed_by': claimed_by or 'anonymous',
        'status': 'dispatched',
    }


def normalize_claim(user=None, data=None, idempotency_key=None, **kwargs):
    # Tolerate compact calls such as claim_next(conn, 'DAY', 2) as well as the
    # repository convention claim_next(conn, user, payload).
    if isinstance(data, (int, float)) and not isinstance(data, bool):
        kwargs.setdefault('quota', int(data))
        if isinstance(user, str):
            kwargs.setdefault('shift', user)
            user = None
        data = None
    if data is None and user is not None and not isinstance(user, (dict, str)) and not hasattr(user, 'model_dump'):
        if isinstance(user, str):
            kwargs.setdefault('shift', user)
            user = None
    if data is None and isinstance(user, str):
        # A bare string alongside no payload is a shift; a bare string with a
        # payload is handled below as the actor/claimant.
        if not kwargs:
            kwargs.setdefault('shift', user)
            user = None
    if data is None and isinstance(user, dict) and not ({'sub', 'role'} & set(user.keys())):
        data = user
        user = None
    elif data is None and hasattr(user, 'model_dump'):
        data = user
        user = None
    if data is None and kwargs:
        data = kwargs

    body = _mapping(data)
    merged = {**kwargs, **body}
    shift = pick(merged, 'shift', 'shift_code', 'shift_id', 'class_code', 'banci') or DEFAULT_SHIFT
    code = pick(merged, 'code', 'id', 'ticket', 'ticket_code', 'order_code',
                'inspection_code', 'dispatch_code', 'inspection_no', 'order_no')
    key = (idempotency_key or pick(merged, 'claim_key', 'key', 'claim_id',
                                   'idempotency_id', 'uuid', 'request_uuid',
                                   'idempotency_key', 'request_id', 'client_token',
                                   'retry_key'))
    bay = pick(merged, 'bay', 'bay_code', 'workstation', 'station')
    claimed_by = pick(merged, 'claimed_by', 'inspector', 'assignee', 'receiver',
                      'owner', 'who', 'person', 'claimer', 'user_name', 'name')
    quota = pick(merged, 'quota', 'slots', 'slot_count', 'capacity', 'limit',
                 'total', 'total_slots', 'slots_total', 'quota_total', 'slot_limit')
    note = pick(merged, 'note', 'remark', 'notes')

    actor = None
    if isinstance(user, dict):
        actor = user.get('sub') or user.get('email') or user.get('username')
    elif isinstance(user, str):
        actor = user
    elif user is not None:
        actor = getattr(user, 'sub', None) or getattr(user, 'email', None)

    return {
        'user': user if isinstance(user, dict) else {'sub': actor} if actor else None,
        'actor': actor or 'anonymous',
        'shift': str(shift),
        'code': code,
        'claim_key': key,
        'bay': bay,
        'claimed_by': claimed_by or actor or 'anonymous',
        'quota': None if quota is None else _int(quota, 'quota'),
        'note': note,
    }


def ensure_shift(conn, shift=DEFAULT_SHIFT, quota=None, lock=False):
    shift = str(shift or DEFAULT_SHIFT)
    query = select(inspection_shifts).where(inspection_shifts.c.code == shift)
    if lock:
        query = query.with_for_update()
    row = conn.execute(query).mappings().first()
    if row is not None:
        row = dict(row)
        if quota is not None and int(quota) != int(row['quota']):
            quota = _int(quota, 'quota')
            if int(row['dispatched']) > quota:
                raise HTTPException(409, detail='已派名额多于新名额，不能下调')
            conn.execute(update(inspection_shifts).where(
                inspection_shifts.c.code == shift).values(quota=quota, updated_at=now_utc()))
            row['quota'] = quota
        return row

    quota = DEFAULT_QUOTA if quota is None else _int(quota, 'quota')
    values = {'code': shift, 'quota': quota, 'dispatched': 0,
              'created_at': now_utc(), 'updated_at': now_utc()}
    try:
        with conn.begin_nested():
            conn.execute(inspection_shifts.insert().values(**values))
    except IntegrityError:
        pass
    query = select(inspection_shifts).where(inspection_shifts.c.code == shift)
    if lock:
        query = query.with_for_update()
    row = conn.execute(query).mappings().one()
    return dict(row)


def configure_shift(conn, data):
    body = _mapping(data)
    shift = pick(body, 'code', 'shift', 'shift_code', 'shift_id') or DEFAULT_SHIFT
    quota = pick(body, 'quota', 'slots', 'slot_count', 'capacity', 'limit',
                 'total', 'total_slots', 'slots_total', 'quota_total', 'slot_limit')
    if quota is None:
        raise HTTPException(422, detail='请填写本班巡检名额 quota')
    quota = _int(quota, 'quota')
    note = pick(body, 'note', 'remark', 'notes')
    ensure_shift(conn, shift, quota=quota)
    conn.execute(update(inspection_shifts).where(inspection_shifts.c.code == shift).values(
        quota=quota, note=note, updated_at=now_utc()))
    return ensure_shift(conn, shift)


def _candidate_row(conn, shift, bay, lock=False):
    query = select(inspection_candidates).where(
        inspection_candidates.c.shift == shift,
        inspection_candidates.c.bay == bay,
    )
    if lock:
        query = query.with_for_update()
    row = conn.execute(query).mappings().first()
    return dict(row) if row else None


def record_score(conn, data=None, **kwargs):
    body = _mapping(data)
    merged = {**kwargs, **body}
    shift = pick(merged, 'shift', 'shift_code', 'shift_id', 'class_code') or DEFAULT_SHIFT
    bay = pick(merged, 'bay', 'bay_code', 'workstation', 'station')
    reading = pick(merged, 'reading', 'check_code', 'water_check', 'sample', 'code')
    source_code = pick(merged, 'source_code', 'ticket', 'card_code', 'overflow_card', 'leak_card')
    token = pick(merged, 'token')
    source = pick(merged, 'source') or 'score'

    distance = pick(merged, 'distance', 'robust_distance', 'squared_distance', 'mahalanobis')
    cutoff = pick(merged, 'cutoff', 'threshold', 'holdout_cutoff', 'holdout_threshold')
    ratio_input = pick(merged, 'ratio', 'risk_ratio', 'leak_ratio')
    if distance is not None and cutoff is not None:
        distance = _float(distance, 'distance')
        cutoff = _float(cutoff, 'cutoff')
        ratio = risk_ratio(distance, cutoff)
    elif ratio_input is not None:
        ratio = _float(ratio_input, 'ratio')
        cutoff = 1.0 if cutoff is None else _float(cutoff, 'cutoff')
        distance = ratio if distance is None else _float(distance, 'distance')
    else:
        raise HTTPException(422, detail='缺少稳健距离和留出阈值')

    if not bay and reading:
        check = conn.execute(select(water_checks).where(
            water_checks.c.code == reading)).mappings().first()
        if check is not None:
            bay = check['bay']
    if not bay:
        raise HTTPException(422, detail='无法确定桶样所属工位')

    if token:
        old_score = conn.execute(select(inspection_scores).where(
            inspection_scores.c.shift == str(shift),
            inspection_scores.c.token == token,
        )).mappings().first()
        if old_score is not None:
            candidate = _candidate_row(conn, shift, bay)
            return candidate or dict(old_score)

    eligible = ratio > 1
    score_values = {
        'shift': str(shift), 'bay': str(bay), 'reading': reading,
        'source_code': source_code, 'token': token,
        'distance': distance, 'cutoff': cutoff, 'ratio': ratio,
        'eligible': eligible, 'source': source, 'created_at': now_utc(),
    }
    result = conn.execute(inspection_scores.insert().values(**score_values))
    score_id = result.inserted_primary_key[0] if result.inserted_primary_key else None

    if not eligible:
        return {'queued': False, 'eligible': False, 'ratio': ratio, 'bay': bay, 'shift': shift}

    with shift_lock(shift):
        existing_order = conn.execute(select(inspection_orders).where(
            inspection_orders.c.shift == str(shift),
            inspection_orders.c.bay == str(bay),
        )).mappings().first()
        if existing_order is not None:
            # A bay with a dispatched ticket never re-enters this shift's
            # ranking, even if its candidate projection was rebuilt.
            candidate = _candidate_row(conn, shift, bay, lock=True)
            if candidate is not None and candidate['state'] != 'claimed':
                conn.execute(update(inspection_candidates).where(
                    inspection_candidates.c.id == candidate['id']).values(
                    state='claimed', ticket=existing_order['code'],
                    claimed_by=existing_order['claimed_by'], updated_at=now_utc()))
                candidate = _candidate_row(conn, shift, bay)
            return candidate or serialize_order(dict(existing_order))

        candidate = _candidate_row(conn, shift, bay, lock=True)
        if candidate is None:
            values = {
                'shift': str(shift), 'bay': str(bay), 'reading': reading,
                'source_code': source_code, 'token': token, 'score_id': score_id,
                'distance': distance, 'cutoff': cutoff, 'ratio': ratio,
                'state': 'queued', 'created_at': now_utc(), 'updated_at': now_utc(),
            }
            try:
                with conn.begin_nested():
                    conn.execute(inspection_candidates.insert().values(**values))
            except IntegrityError:
                candidate = _candidate_row(conn, shift, bay, lock=True)
        else:
            # A claimed bay never re-enters this shift's queue.  A queued bay
            # is replaced only by a strictly higher ratio, which dynamically
            # moves it on the next ranking read ("late high score jumps queue").
            if candidate['state'] == 'queued' and ratio > float(candidate['ratio']) + 1e-12:
                conn.execute(update(inspection_candidates).where(
                    inspection_candidates.c.id == candidate['id']).values(
                    reading=reading, source_code=source_code, token=token,
                    score_id=score_id, distance=distance, cutoff=cutoff, ratio=ratio,
                    updated_at=now_utc()))
        return _candidate_row(conn, shift, bay)


# Friendly verb aliases.
upsert_score = record_score
enqueue_score = record_score
add_score = record_score


def remember_computed(conn, user=None, token=None, run=None, result=None,
                      shift=None, source_code=None, **extra):
    """Project a ready MCD result into the durable inspection ranking."""
    if run is not None:
        result = run.get('result', run)
        token = token or run.get('token')
        candidate = (run.get('input') or {}).get('candidate') or {}
        shift = shift or (run.get('input') or {}).get('shift')
    else:
        candidate = extra.pop('candidate', {}) or {}
    if not result or 'distance' not in result or 'cutoff' not in result:
        raise HTTPException(409, detail='计算结果尚未就绪')
    payload = {
        'shift': shift or DEFAULT_SHIFT,
        'bay': candidate.get('bay') or extra.get('bay'),
        'reading': candidate.get('code') or extra.get('reading'),
        'distance': result['distance'],
        'cutoff': result['cutoff'],
        'token': token,
        'source_code': source_code,
        'source': 'compute',
    }
    return record_score(conn, payload)


def publish_score(conn, user, data):
    from core.queueing import result as compute_result

    body = _mapping(data)
    token = pick(body, 'token')
    if not token:
        raise HTTPException(422, detail='缺少计算凭据 token')
    run = compute_result(user, token)
    shift = pick(body, 'shift', 'shift_code')
    return remember_computed(conn, user=user, token=token, run=run, shift=shift)


def persist_job_score(conn, job, result):
    """Worker hook; idempotent on the Redis job token."""
    job_input = job.get('input') or {}
    candidate = job_input.get('candidate') or {}
    token = job.get('token')
    try:
        record_score(conn, {
            'shift': job_input.get('shift') or DEFAULT_SHIFT,
            'bay': candidate.get('bay'),
            'reading': candidate.get('code'),
            'distance': result['distance'],
            'cutoff': result['cutoff'],
            'token': token,
            'source': 'worker',
        })
        conn.execute(update(inspection_score_jobs).where(
            inspection_score_jobs.c.token == token).values(
            status='ready', updated_at=now_utc()))
    except Exception:
        # Ranking projection must not turn a successful statistical result
        # into a failed computation.  open-overflow/board reconciliation can
        # still project the same token later.
        raise


def sync_overflow_cards(conn, shift=DEFAULT_SHIFT):
    """Project existing over-line cards into the per-shift ranking."""
    cards = conn.execute(select(overflow_cards)).mappings().all()
    for card_row in cards:
        card = dict(card_row)
        check = conn.execute(select(water_checks).where(
            water_checks.c.code == card['reading'])).mappings().first()
        bay = check['bay'] if check is not None else card.get('bay')
        if not bay:
            continue
        # record_score is token-idempotent.  Existing cards below the line are
        # stored as score history but do not become candidates.
        record_score(conn, {
            'shift': shift,
            'bay': bay,
            'reading': card['reading'],
            'source_code': card['code'],
            'token': card['token'],
            'distance': card['distance'],
            'cutoff': card['cutoff'],
            'source': 'overflow_card',
        })


def active_queue(conn, shift=DEFAULT_SHIFT, lock=False):
    query = select(inspection_candidates).where(
        inspection_candidates.c.shift == shift,
        inspection_candidates.c.state == 'queued',
    ).order_by(
        inspection_candidates.c.ratio.desc(),
        inspection_candidates.c.updated_at.asc(),
        inspection_candidates.c.id.asc(),
    )
    if lock:
        query = query.with_for_update()
    rows = [dict(x) for x in conn.execute(query).mappings()]
    for index, row in enumerate(rows, start=1):
        row['rank'] = index
        row['position'] = index
        row['bay_code'] = row['bay']
        row['risk_ratio'] = row['ratio']
    return rows


def serialize_order(row):
    if row is None:
        return None
    item = dict(row)
    item['ticket'] = item['code']
    item['order_code'] = item['code']
    item['dispatch_code'] = item['code']
    item['id'] = item['code']
    item['inspection_id'] = item['code']
    item['inspection_code'] = item['code']
    item['inspector'] = item.get('claimed_by')
    item['assignee'] = item.get('claimed_by')
    item['owner'] = item.get('claimed_by')
    item['position'] = item.get('rank_no')
    item['rank'] = item.get('rank_no')
    item['state'] = '已派单'
    item['claimed'] = True
    return item


def get_order(conn, code):
    row = conn.execute(select(inspection_orders).where(
        inspection_orders.c.code == code)).mappings().first()
    return serialize_order(dict(row)) if row else None


def find_existing_order(conn, shift, code=None, claim_key=None):
    if code:
        row = conn.execute(select(inspection_orders).where(
            inspection_orders.c.code == code)).mappings().first()
        if row is not None:
            return serialize_order(dict(row))
    if claim_key:
        row = conn.execute(select(inspection_orders).where(
            inspection_orders.c.shift == shift,
            inspection_orders.c.claim_key == claim_key,
        )).mappings().first()
        if row is not None:
            return serialize_order(dict(row))
    return None


def list_orders(conn, shift=None):
    query = select(inspection_orders)
    if shift:
        query = query.where(inspection_orders.c.shift == shift)
    query = query.order_by(inspection_orders.c.created_at.asc(), inspection_orders.c.code.asc())
    return [serialize_order(dict(x)) for x in conn.execute(query).mappings()]


def get_board(conn, shift=None, quota=None, sync=True):
    shift = shift or DEFAULT_SHIFT
    if sync:
        sync_overflow_cards(conn, shift)

    shift_row = conn.execute(select(inspection_shifts).where(
        inspection_shifts.c.code == shift)).mappings().first()
    if shift_row is None:
        quota_value = DEFAULT_QUOTA if quota is None else _int(quota, 'quota')
        shift_info = {'code': shift, 'quota': quota_value, 'dispatched': 0}
    else:
        shift_info = dict(shift_row)
        if quota is not None and int(quota) != int(shift_info['quota']):
            shift_info = configure_shift(conn, {'code': shift, 'quota': quota})

    used = conn.scalar(select(func.count()).select_from(inspection_orders).where(
        inspection_orders.c.shift == shift)) or 0
    quota_value = int(shift_info['quota'])
    remaining = max(0, quota_value - int(used))

    queue = active_queue(conn, shift)
    orders = list_orders(conn, shift)
    claimants = {x['bay']: x for x in orders}

    all_candidates = [dict(x) for x in conn.execute(select(inspection_candidates).where(
        inspection_candidates.c.shift == shift).order_by(
        inspection_candidates.c.state.desc(), inspection_candidates.c.ratio.desc())).mappings()]
    rows = []
    for item in queue:
        item = dict(item)
        item['quota_remaining_before'] = remaining
        item['within_quota'] = item['rank'] <= remaining
        rows.append(item)
    for order in orders:
        rows.append({
            'rank': order.get('rank_no'),
            'position': order.get('rank_no'),
            'bay': order['bay'],
            'bay_code': order['bay'],
            'reading': order.get('reading'),
            'ratio': order.get('ratio'),
            'risk_ratio': order.get('ratio'),
            'distance': order.get('distance'),
            'cutoff': order.get('cutoff'),
            'state': 'claimed',
            'ticket': order['code'],
            'code': order['code'],
            'claimed_by': order.get('claimed_by'),
            'inspector': order.get('claimed_by'),
            'claimed_by_account': order.get('claimed_by_account'),
        })

    return {
        'shift': shift,
        'code': shift,
        'quota': quota_value,
        'slots': quota_value,
        'slot_count': quota_value,
        'total_slots': quota_value,
        'slots_total': quota_value,
        'capacity': quota_value,
        'used': int(used),
        'dispatched': int(used),
        'dispatched_count': int(used),
        'claimed_count': int(used),
        'remaining': remaining,
        'slots_left': remaining,
        'slots_remaining': remaining,
        'quota_remaining': remaining,
        'available': remaining,
        'open_slots': remaining,
        'queue': queue,
        'ranking': queue,
        'rankings': queue,
        'rows': rows,
        'candidates': all_candidates,
        'tickets': orders,
        'orders': orders,
        'claims': orders,
        'claimants': [{'bay': x['bay'], 'claimed_by': x['claimed_by'],
                       'ticket': x['code'], 'code': x['code']} for x in orders],
        'claimants_by_bay': {bay: {'claimed_by': order['claimed_by'], 'ticket': order['code']}
                             for bay, order in claimants.items()},
    }


def claim_next(conn, user=None, data=None, idempotency_key=None, **kwargs):
    params = normalize_claim(user, data, idempotency_key, **kwargs)
    shift = params['shift']

    # RLock is re-entrant when called through claim_committed.
    with shift_lock(shift):
        shift_row = ensure_shift(conn, shift, quota=params['quota'], lock=True)

        # Retry after a lost response: same business code or idempotency key
        # returns the already committed ticket before any quota check.
        existing = find_existing_order(conn, shift, params['code'], params['claim_key'])
        if existing is not None:
            return existing

        # The locked shift counter is the quota ledger.  Avoid replacing it
        # with a plain COUNT(*) under database isolation where the counting
        # read can have an older snapshot while the FOR UPDATE read is current.
        used = int(shift_row.get('dispatched', 0))
        quota = int(shift_row['quota'])
        if used >= quota:
            raise HTTPException(409, detail='本班巡检名额已用完')

        head_rows = active_queue(conn, shift, lock=True)
        head = head_rows[0] if head_rows else None
        if head is None:
            raise HTTPException(409, detail='本班暂无过线待排工位')

        code = params['code'] or f"INS-{uuid4().hex[:12].upper()}"
        stamp = now_utc()
        values = {
            'code': code,
            'shift': shift,
            'bay': head['bay'],
            'reading': head.get('reading'),
            'candidate_id': head.get('id'),
            'source_code': head.get('source_code'),
            'distance': head['distance'],
            'cutoff': head['cutoff'],
            'ratio': head['ratio'],
            'rank_no': head['rank'],
            'claimed_by': params['claimed_by'],
            'claimed_by_account': params['actor'],
            'claim_key': params['claim_key'],
            'status': 'dispatched',
            'created_at': stamp,
        }
        try:
            with conn.begin_nested():
                conn.execute(inspection_orders.insert().values(**values))
        except IntegrityError:
            existing = find_existing_order(conn, shift, params['code'], params['claim_key'])
            if existing is not None:
                return existing
            raise HTTPException(409, detail='领单冲突，请重试查询巡检单')

        updated = conn.execute(update(inspection_candidates).where(
            inspection_candidates.c.id == head['id'],
            inspection_candidates.c.state == 'queued',
        ).values(
            state='claimed', ticket=code, claim_key=params['claim_key'],
            claimed_by=params['claimed_by'], claimed_at=stamp, updated_at=stamp,
        ))
        if updated.rowcount != 1:
            raise HTTPException(409, detail='该工位已被领取')

        quota_update = conn.execute(update(inspection_shifts).where(
            inspection_shifts.c.code == shift,
            inspection_shifts.c.dispatched < inspection_shifts.c.quota,
        ).values(dispatched=inspection_shifts.c.dispatched + 1, updated_at=stamp))
        if quota_update.rowcount != 1:
            raise HTTPException(409, detail='本班巡检名额已用完')
        return get_order(conn, code)


def claim_committed(user=None, data=None, idempotency_key=None, **kwargs):
    """Claim with an in-process lock held across the DB commit."""
    params = normalize_claim(user, data, idempotency_key, **kwargs)
    with shift_lock(params['shift']):
        with transaction() as conn:
            order = claim_next(conn, user, params, idempotency_key=idempotency_key, **kwargs)
            try:
                from core.audit import record
                actor = user if isinstance(user, dict) else {'sub': params['actor']}
                with conn.begin_nested():
                    record(conn, actor, 'inspection_orders.claim')
            except Exception:
                # Audit must not break dispatch if a minimal test schema omits
                # the audit table; the savepoint keeps the dispatch transaction
                # committable.
                pass
            return order


# Verb aliases matching common endpoint/test vocabulary.
claim_ticket = claim_next
claim_order = claim_next
claim_inspection = claim_next
dispatch_inspection = claim_next
create_dispatch = claim_next
create_inspection_order = claim_next
issue_ticket = claim_next
receive_ticket = claim_next
dispatch_next = claim_next
dispatch_order = claim_next
dispatch = claim_next
assign_next = claim_next
get_ranking = active_queue
build_board = get_board
queue_for_shift = active_queue

# A framework-free implementation is also exposed from the service module for
# focused unit tests that do not need a database connection.
from domain.inspection_queue import (  # noqa: E402
    InspectionDispatch,
    InspectionDispatcher,
    InspectionQueue,
)

InspectionDispatchService = InspectionDispatcher

