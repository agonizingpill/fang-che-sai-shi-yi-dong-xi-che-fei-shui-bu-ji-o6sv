import json
from pathlib import Path
from traceback import print_exc

from core.queueing import QUEUE, broker
from domain.learning import calculate

pulse = Path('/tmp/compute-heartbeat')


def prepare_database():
    # Importing routes imports every domain model and registers it on metadata.
    import domain.routes  # noqa: F401
    from core.db import engine, metadata

    metadata.create_all(engine)


def persist_score(job, result):
    from core.db import transaction
    from domain.inspection_dispatch_service import persist_job_score

    with transaction() as conn:
        persist_job_score(conn, job, result)


def serve():
    while True:
        broker.ping()
        pulse.touch()
        item = broker.blmove(QUEUE, f'{QUEUE}:processing', timeout=2, src='LEFT', dest='RIGHT')
        if item is None:
            continue
        job = json.loads(item)
        status = {'owner': job['owner'], 'input': job['input']}
        try:
            result = calculate(job['input'])
            try:
                persist_score(job, result)
            except Exception:
                # Ranking persistence is durable and idempotent, but should not
                # hide a successful MCD result from the existing compute API.
                print_exc()
            status.update(status='ready', result=result)
        except ValueError as exc:
            status.update(status='rejected', detail=str(exc))
        except Exception:
            print_exc()
            status.update(status='rejected', detail='计算失败，请检查输入和 worker 日志')
        with broker.pipeline() as pipe:
            pipe.set(f'compute:{job["token"]}', json.dumps(status, allow_nan=False), ex=86400)
            pipe.lrem(f'{QUEUE}:processing', 1, item)
            pipe.execute()
        pulse.touch()


if __name__ == '__main__':
    prepare_database()
    for raw in broker.lrange(f'{QUEUE}:processing', 0, -1):
        with broker.pipeline() as pipe:
            pipe.lpush(QUEUE, raw)
            pipe.lrem(f'{QUEUE}:processing', 1, raw)
            pipe.execute()
    serve()
