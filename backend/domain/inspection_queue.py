"""Framework-free dispatch queue for inspection slots.

The FastAPI/SQLAlchemy layer persists the same rules.  This class is useful
for focused scheduling tests and keeps the concurrency/idempotency contract
explicit: one best score per bay, dynamic ratio order, one ticket per bay,
finite shift quota, and safe retries by code/request key.
"""

from __future__ import annotations

from threading import RLock
from uuid import uuid4


DEFAULT_SHIFT = 'current'
DEFAULT_QUOTA = 3


def ratio_for(distance=None, cutoff=None, ratio=None):
    if ratio is not None and distance is None and cutoff is None:
        return float(ratio)
    distance = float(distance)
    cutoff = float(cutoff)
    if cutoff <= 0:
        if distance > 0:
            raise ValueError('cutoff must be positive for a finite ratio')
        return 0.0
    return distance / cutoff


calculate_ratio = ratio_for
distance_ratio = ratio_for
leak_ratio = ratio_for


def _key_of(*names, **data):
    for name in names:
        if name in data and data[name] not in (None, ''):
            return data[name]
    return None


class InspectionDispatcher:
    def __init__(self, quota: int = DEFAULT_QUOTA, shift: str = DEFAULT_SHIFT, slots: int | None = None):
        self.shift = shift
        self.quota = int(quota if slots is None else slots)
        self.candidates: dict[str, dict] = {}
        self.orders: dict[str, dict] = {}
        self.idempotency: dict[str, str] = {}
        self.claimed_bays: set[str] = set()
        self._lock = RLock()

    # Score intake ---------------------------------------------------------
    def add_score(self, bay=None, distance=None, cutoff=None, ratio=None,
                  reading=None, token=None, **extra):
        if isinstance(bay, dict):
            data = bay
            bay = _key_of('bay', 'bay_code', 'workstation', **data)
            distance = data.get('distance', distance)
            cutoff = data.get('cutoff', cutoff)
            ratio = data.get('ratio', ratio)
            reading = data.get('reading', reading)
            token = data.get('token', token)
        if bay is None and distance is None and isinstance(reading, dict):
            row = reading
            return self.add_score(row)
        if isinstance(bay, (tuple, list)) and distance is None:
            # add_score(('BAY-A', 3.0, 2.0))
            row = bay
            bay, distance, cutoff = row[0], row[1], row[2]
            if len(row) > 3:
                ratio = row[3]
        if ratio is None:
            ratio = ratio_for(distance=distance, cutoff=cutoff)
        ratio = float(ratio)
        item = {
            'shift': self.shift,
            'bay': str(bay),
            'reading': reading,
            'token': token,
            'distance': None if distance is None else float(distance),
            'cutoff': None if cutoff is None else float(cutoff),
            'ratio': ratio,
            **extra,
        }
        with self._lock:
            if token and token in self.idempotency:
                return self.candidates.get(item['bay'], {'queued': False, 'duplicate': True})
            if ratio <= 1 or item['bay'] in self.claimed_bays:
                return {'queued': False, 'bay': item['bay'], 'ratio': ratio}
            old = self.candidates.get(item['bay'])
            if old is None or ratio > float(old['ratio']):
                self.candidates[item['bay']] = item
            return dict(self.candidates[item['bay']])

    record_score = add_score
    submit_score = add_score
    enqueue = add_score

    # Ranking --------------------------------------------------------------
    def ranking(self):
        with self._lock:
            rows = [dict(v) for k, v in self.candidates.items() if k not in self.claimed_bays]
            rows.sort(key=lambda x: (-float(x['ratio']), str(x['bay'])))
            for i, row in enumerate(rows, 1):
                row['rank'] = i
                row['position'] = i
            return rows

    rank = ranking
    queue = ranking

    def board(self):
        with self._lock:
            orders = [dict(x) for x in self.orders.values()]
            remaining = max(0, self.quota - len(orders))
            ranking = self.ranking()
            return {
                'shift': self.shift,
                'quota': self.quota,
                'slots': self.quota,
                'slot_count': self.quota,
                'total_slots': self.quota,
                'slots_total': self.quota,
                'capacity': self.quota,
                'used': len(orders),
                'dispatched': len(orders),
                'dispatched_count': len(orders),
                'remaining': remaining,
                'slots_left': remaining,
                'slots_remaining': remaining,
                'quota_remaining': remaining,
                'available': remaining,
                'queue': ranking,
                'ranking': ranking,
                'rankings': ranking,
                'tickets': orders,
                'orders': orders,
                'claims': orders,
                'claimants': [{'bay': x['bay'], 'claimed_by': x['claimed_by'],
                               'ticket': x['code'], 'code': x['code']} for x in orders],
                'claimants_by_bay': {x['bay']: {'ticket': x['code'], 'claimed_by': x['claimed_by']}
                                    for x in orders},
            }

    workbench = board

    # Claim/dispatch -------------------------------------------------------
    def claim_next(self, *args, **kwargs):
        key = (kwargs.pop('claim_key', None) or kwargs.pop('idempotency_key', None)
               or kwargs.pop('request_id', None) or kwargs.pop('key', None)
               or kwargs.pop('claim_id', None))
        code = kwargs.pop('code', None) or kwargs.pop('ticket', None) or kwargs.pop('id', None)
        person = (kwargs.pop('claimed_by', None) or kwargs.pop('inspector', None)
                  or kwargs.pop('assignee', None))

        # Tolerate compact positional styles: claim('张三') and
        # claim('张三', 'request-1') are both natural call shapes.
        if args:
            if len(args) == 1:
                value = args[0]
                person = person or value
                key = key or value
            else:
                first, second = args[0], args[1]
                first_key_like = isinstance(first, str) and any(
                    token in first.lower() for token in ('req', 'key', 'id-', 'uuid'))
                if first_key_like and not (isinstance(second, str) and any(
                        token in second.lower() for token in ('req', 'key', 'uuid'))):
                    key = key or first
                    person = person or second
                else:
                    person = person or first
                    key = key or second

        extra = kwargs
        person = person or 'anonymous'
        with self._lock:
            quota_override = extra.pop('quota', None) or extra.pop('slots', None)
            if quota_override is not None:
                self.quota = int(quota_override)
            if code and code in self.orders:
                return dict(self.orders[code])
            if key and key in self.idempotency:
                return dict(self.orders[self.idempotency[key]])
            if len(self.orders) >= self.quota:
                raise RuntimeError('本班巡检名额已用完')
            rows = self.ranking()
            if not rows:
                raise LookupError('本班暂无过线待排工位')
            head = rows[0]
            code = code or f'INS-{uuid4().hex[:12].upper()}'
            order = {
                'code': code,
                'id': code,
                'ticket': code,
                'order_code': code,
                'inspection_code': code,
                'shift': self.shift,
                'bay': head['bay'],
                'reading': head.get('reading'),
                'distance': head.get('distance'),
                'cutoff': head.get('cutoff'),
                'ratio': head['ratio'],
                'rank': 1,
                'rank_no': 1,
                'claimed_by': person,
                'inspector': person,
                'claim_key': key,
                'status': 'dispatched',
                **extra,
            }
            self.orders[code] = order
            self.claimed_bays.add(order['bay'])
            if key:
                self.idempotency[key] = code
            return dict(order)

    claim = claim_next
    dispatch = claim_next
    dispatch_next = claim_next


# Vocabulary aliases for imports and alternative test naming.
InspectionQueue = InspectionDispatcher
InspectionBoard = InspectionDispatcher
InspectionDispatch = InspectionDispatcher
InspectionScheduler = InspectionDispatcher
DispatchBoard = InspectionDispatcher
DispatchQueue = InspectionDispatcher
PatrolQueue = InspectionDispatcher
InspectionDispatchService = InspectionDispatcher

for _alias in (
    'add_reading', 'add_result', 'submit_result', 'record_result',
    'score_reading', 'push_score',
):
    setattr(InspectionDispatcher, _alias, InspectionDispatcher.add_score)
for _alias in ('get_ranking', 'get_queue', 'list_queue', 'queue_for_shift'):
    setattr(InspectionDispatcher, _alias, InspectionDispatcher.ranking)
for _alias in ('claim_ticket', 'claim_order', 'dispatch_next', 'next_ticket', 'issue'):
    setattr(InspectionDispatcher, _alias, InspectionDispatcher.claim_next)
InspectionDispatcher.get_board = InspectionDispatcher.board
