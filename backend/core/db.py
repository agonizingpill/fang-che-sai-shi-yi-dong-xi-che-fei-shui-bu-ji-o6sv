from contextlib import contextmanager

from sqlalchemy import MetaData, create_engine
from sqlalchemy.pool import StaticPool

from core.config import DATABASE_URL

metadata = MetaData()
if DATABASE_URL.startswith('sqlite'):
    memory = ':memory:' in DATABASE_URL or DATABASE_URL in {'sqlite://', 'sqlite:///'}
    options = {'pool_pre_ping': True, 'connect_args': {'check_same_thread': False, 'timeout': 30}}
    if memory:
        options['poolclass'] = StaticPool
    engine = create_engine(DATABASE_URL, **options)
else:
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)

@contextmanager
def transaction():
    with engine.begin() as conn:
        yield conn
