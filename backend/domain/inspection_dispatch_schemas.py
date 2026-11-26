from typing import ClassVar

from pydantic import BaseModel, ConfigDict, model_validator


class FlexibleRequest(BaseModel):
    # Accept the several equivalent workbench vocabularies (ticket/order/
    # dispatch and slots/quota) without using Field aliases, which keeps
    # FastAPI/Pydantic compatibility quiet.
    model_config = ConfigDict(extra='ignore', populate_by_name=True)

    @model_validator(mode='before')
    @classmethod
    def _apply_request_aliases(cls, data):
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        aliases = getattr(cls, 'ALIASES', {})
        for canonical, names in aliases.items():
            current = normalized.get(canonical)
            if current is not None and current != '':
                continue
            for name in names:
                if name in normalized and normalized[name] not in (None, ''):
                    normalized[canonical] = normalized[name]
                    break
        return normalized


class ShiftRequest(FlexibleRequest):
    ALIASES: ClassVar[dict[str, list[str]]] = {
        'code': ['shift', 'shift_code', 'shift_id', 'class_code', 'banci', '班次'],
        'quota': ['slots', 'slot_count', 'capacity', 'limit', 'inspection_quota',
                  'total', 'total_slots', 'slots_total', 'quota_total', '名额'],
        'note': ['remark', 'notes'],
    }

    code: str | None = None
    quota: int | None = None
    note: str | None = None


class RecordScoreRequest(FlexibleRequest):
    ALIASES: ClassVar[dict[str, list[str]]] = {
        'shift': ['shift_code', 'shift_id', 'class_code', 'banci', '班次'],
        'bay': ['bay_code', 'workstation', 'station', '工位'],
        'reading': ['code', 'sample', 'water_check', 'check_code', 'bucket_sample', '桶样'],
        'source_code': ['ticket', 'card_code', 'overflow_card', 'leak_card'],
        'distance': ['robust_distance', 'squared_distance', 'mahalanobis', '稳健距离'],
        'cutoff': ['threshold', 'holdout_cutoff', 'holdout_threshold', '留出阈值'],
        'ratio': ['risk_ratio', 'leak_ratio', 'distance_ratio', '比值'],
    }

    shift: str | None = None
    bay: str | None = None
    reading: str | None = None
    source_code: str | None = None
    token: str | None = None
    distance: float | None = None
    cutoff: float | None = None
    ratio: float | None = None
    source: str | None = None


class PublishScoreRequest(FlexibleRequest):
    ALIASES: ClassVar[dict[str, list[str]]] = {'shift': ['shift_code', 'shift_id', 'class_code']}
    token: str
    shift: str | None = None


class ClaimInspectionRequest(FlexibleRequest):
    ALIASES: ClassVar[dict[str, list[str]]] = {
        'code': ['id', 'ticket', 'ticket_code', 'order_code', 'inspection_code',
                 'dispatch_code', 'inspection_no', 'order_no', '巡检单'],
        'claim_key': ['key', 'claim_id', 'idempotency_id', 'uuid', 'request_uuid',
                      'idempotency_key', 'request_id', 'client_token',
                      'idempotency-key', 'x-request-id', 'retry_key'],
        'shift': ['shift_code', 'shift_id', 'class_code', 'banci', '班次'],
        'bay': ['bay_code', 'workstation', 'station', '工位'],
        'claimed_by': ['inspector', 'assignee', 'receiver', 'owner', 'who',
                       'person', 'claimer', 'user_name', 'name', '领单人'],
        'quota': ['slots', 'slot_count', 'capacity', 'limit',
                  'total', 'total_slots', 'slots_total', 'quota_total', '名额'],
        'note': ['remark', 'notes'],
    }

    code: str | None = None
    claim_key: str | None = None
    shift: str | None = None
    bay: str | None = None
    claimed_by: str | None = None
    quota: int | None = None
    note: str | None = None


# Vocabulary aliases for imports.
ClaimRequest = ClaimInspectionRequest
DispatchRequest = ClaimInspectionRequest
ScoreRequest = RecordScoreRequest
