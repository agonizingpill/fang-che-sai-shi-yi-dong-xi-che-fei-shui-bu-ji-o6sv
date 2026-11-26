from datetime import datetime, timezone

from core.queueing import submit, result
from core.records import get, insert, need, scan, update
from domain.wash_bays_model import wash_bays
from domain.water_checks_model import water_checks
from domain.overflow_cards_model import overflow_cards
from domain.water_handoffs_model import water_handoffs
from domain.inspection_dispatch_model import inspection_score_jobs
from domain.inspection_dispatch_service import remember_computed


def score_leak(conn, user, data):
    row=get(conn,water_checks,data.reading)
    refs=[x for x in scan(conn,water_checks) if x['bay']==row['bay'] and x['baseline'] and x['code']!=row['code']]
    need(len(refs)>=24,'同一工位的签认基线不足')
    payload={'candidate':row,'reference':refs}
    shift=getattr(data,'shift',None) or 'current'
    payload['shift']=shift
    queued=submit(user,payload)
    conn.execute(inspection_score_jobs.insert().values(
        token=queued['token'], shift=shift, reading=row['code'],
        requested_by=user['sub'], status='queued',
        created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc)))
    return queued



def open_overflow(conn, user, data):
    run=result(user,data.token); m=run['result']
    need(m['distance']>m['cutoff'],'稳健距离无异常证据')
    card=insert(conn,overflow_cards,code=data.code,reading=run['input']['candidate']['code'],
                distance=m['distance'],cutoff=m['cutoff'],state='待补膜复查',token=data.token)
    remember_computed(
        conn, user=user, run=run, token=data.token,
        shift=getattr(data,'shift',None) or run.get('input',{}).get('shift'),
        source_code=data.code,
    )
    return card


def confirm_patch(conn, user, data):
    row=get(conn,overflow_cards,data.ticket,lock=True)
    need(row['state']=='待补膜复查' and data.reason.startswith('PATCH-'),'缺有效补膜凭证或已处置')
    return update(conn,overflow_cards,data.ticket,state='可移交 '+data.reason)
