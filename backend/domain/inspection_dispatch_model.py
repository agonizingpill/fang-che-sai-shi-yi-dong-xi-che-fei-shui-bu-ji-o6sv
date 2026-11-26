from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Table,
    UniqueConstraint,
)

from core.db import metadata


def _timestamp():
    # Kept as a Python callable so SQLite and MySQL fixtures behave alike.
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)


# One row per class/shift.  ``dispatched`` is the reserved quota ledger.
inspection_shifts = Table(
    'inspection_shifts', metadata,
    Column('code', String(160), primary_key=True),
    Column('quota', Integer, nullable=False),
    Column('dispatched', Integer, nullable=False, default=0),
    Column('note', String(255)),
    Column('created_at', DateTime(timezone=True), nullable=False, default=_timestamp),
    Column('updated_at', DateTime(timezone=True), nullable=False, default=_timestamp, onupdate=_timestamp),
    CheckConstraint('quota >= 0', name='ck_inspection_shifts_quota_nonnegative'),
    CheckConstraint('dispatched >= 0', name='ck_inspection_shifts_used_nonnegative'),
    CheckConstraint('dispatched <= quota', name='ck_inspection_shifts_used_within_quota'),
)


# Every computed leak score can be persisted here.  This is the durable part
# that allows a scorer/worker to be interrupted without losing ranked bays.
inspection_scores = Table(
    'inspection_scores', metadata,
    Column('id', Integer, primary_key=True, autoincrement=True),
    Column('shift', String(160), nullable=False, index=True),
    Column('bay', String(160), nullable=False, index=True),
    Column('reading', String(160)),
    Column('source_code', String(160)),
    Column('token', String(160)),
    Column('distance', Float, nullable=False),
    Column('cutoff', Float, nullable=False),
    Column('ratio', Float, nullable=False),
    Column('eligible', Boolean, nullable=False, default=True),
    Column('source', String(32), nullable=False, default='score'),
    Column('created_at', DateTime(timezone=True), nullable=False, default=_timestamp),
    UniqueConstraint('shift', 'token', name='uq_inspection_scores_shift_token'),
    Index('ix_inspection_scores_shift_bay', 'shift', 'bay'),
)


# Exactly one live best candidate per shift/bay.  Claimed rows stay here for
# the workbench history but leave the active ranking.
inspection_candidates = Table(
    'inspection_candidates', metadata,
    Column('id', Integer, primary_key=True, autoincrement=True),
    Column('shift', String(160), nullable=False),
    Column('bay', String(160), nullable=False),
    Column('reading', String(160)),
    Column('source_code', String(160)),
    Column('token', String(160)),
    Column('score_id', Integer),
    Column('distance', Float, nullable=False),
    Column('cutoff', Float, nullable=False),
    Column('ratio', Float, nullable=False),
    Column('state', String(32), nullable=False, default='queued'),
    Column('ticket', String(160)),
    Column('claim_key', String(255)),
    Column('claimed_by', String(160)),
    Column('created_at', DateTime(timezone=True), nullable=False, default=_timestamp),
    Column('updated_at', DateTime(timezone=True), nullable=False, default=_timestamp, onupdate=_timestamp),
    Column('claimed_at', DateTime(timezone=True)),
    UniqueConstraint('shift', 'bay', name='uq_inspection_candidates_shift_bay'),
    Index('ix_inspection_candidates_rank', 'shift', 'state', 'ratio'),
)


inspection_orders = Table(
    'inspection_orders', metadata,
    Column('code', String(160), primary_key=True),
    Column('shift', String(160), nullable=False),
    Column('bay', String(160), nullable=False),
    Column('reading', String(160)),
    Column('candidate_id', Integer),
    Column('source_code', String(160)),
    Column('distance', Float, nullable=False),
    Column('cutoff', Float, nullable=False),
    Column('ratio', Float, nullable=False),
    Column('rank_no', Integer, nullable=False, default=1),
    Column('claimed_by', String(160), nullable=False),
    Column('claimed_by_account', String(160)),
    Column('claim_key', String(255)),
    Column('status', String(32), nullable=False, default='已派单'),
    Column('created_at', DateTime(timezone=True), nullable=False, default=_timestamp),
    UniqueConstraint('shift', 'bay', name='uq_inspection_orders_shift_bay'),
    UniqueConstraint('shift', 'claim_key', name='uq_inspection_orders_shift_claim_key'),
    Index('ix_inspection_orders_shift_created', 'shift', 'created_at'),
)


inspection_score_jobs = Table(
    'inspection_score_jobs', metadata,
    Column('token', String(160), primary_key=True),
    Column('shift', String(160), nullable=False),
    Column('reading', String(160)),
    Column('requested_by', String(160), nullable=False),
    Column('status', String(32), nullable=False, default='queued'),
    Column('created_at', DateTime(timezone=True), nullable=False, default=_timestamp),
    Column('updated_at', DateTime(timezone=True), nullable=False, default=_timestamp, onupdate=_timestamp),
)


# Descriptive aliases for callers/tests using the alternate vocabulary from
# the workbench request.
inspection_tickets = inspection_orders
inspection_dispatches = inspection_orders
inspection_dispatch = inspection_orders
inspection_queue = inspection_candidates
