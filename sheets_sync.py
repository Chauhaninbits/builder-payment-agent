"""Optional one-way mirror. No pre-existing tab is adopted."""
import os,re,threading,uuid
from contextlib import closing
from desk import digest,stored,write_record,now

def matrix(rows):
    yield ['Builder','Amount','Currency','Payment date','Bank reference','Account','Bank','Source','Page','Row','Decision','ID','Currency basis','Received by']
    for x in rows:
        if x['status']=='verified' and (not x.get('assumed_currency') or x.get('sample_inr') and x['currency']=='INR'):
            yield [x['builder'],float(x['amount']),x['currency'],x['date'],x['reference'],x['account'],x['bank'],
                   x['label'],x['page'],x['row'],x['reason'],x['id'],x.get('currency_source') or ('Reviewer' if x['reason']=='Reviewer correction' else 'Source record'),', '.join(x.get('employees',[]))]

def request_rows(sheet,values,previous):
    height=max(previous,len(values))
    sid=sheet['sheetId']
    req=[]
    for kind,n,attr in [('ROWS',height,'rowCount'),('COLUMNS',len(values[0]),'columnCount')]:
        size=sheet['gridProperties'][attr]
        if size<n:req.append({'appendDimension':dict(sheetId=sid,dimension=kind,length=n-size)})
    def cell(v):
        return {'userEnteredValue':{'numberValue':v} if isinstance(v,(int,float)) else {'stringValue':str(v if v is not None else "")}}
    req.append({'updateCells':dict(range=dict(sheetId=sid,startRowIndex=0,endRowIndex=height,startColumnIndex=0,endColumnIndex=len(values[0])),
       fields='userEnteredValue',rows=[{'values':[cell(v) for v in row]} for row in values])})
    return {'requests':req}

def sync_once(desk,sid,client):
    if not re.fullmatch(r'[A-Za-z0-9_-]+',sid):raise ValueError('Invalid spreadsheet identifier')
    data=desk.snapshot()
    values=list(matrix(data['rows']))
    url='https://sheets.googleapis.com/v4/spreadsheets/'+sid
    with closing(desk.db()) as db:
        k='mirror:'+sid
        state=stored(db,k,{})
        if not data['sources'] or state.get('hash')==digest(values):return
        def post(body):
            res=client.post(url+':batchUpdate',json=body,timeout=45)
            res.raise_for_status()
            return res.json()
        if not state:
            if len(values)==1:return
            title='Verified receipts '+uuid.uuid4().hex[:8]
            props=post({'requests':[{'addSheet':{'properties':dict(title=title,gridProperties=dict(frozenRowCount=1))}}]})['replies'][0]['addSheet']['properties']
            state=dict(title=title,id=props['sheetId'],count=0)
            write_record(db,k,state);db.commit()
        else:
            res=client.get(url,params={'fields':'sheets(properties(sheetId,title,gridProperties))'},timeout=30)
            res.raise_for_status()
            props=next(t['properties'] for t in res.json()['sheets'] if t['properties']['sheetId']==state['id'])
            if props['title']!=state['title']:raise ValueError('Mirror renamed')
        post(request_rows(props,values,state['count']))
        state.update(count=len(values),hash=digest(values),updated=now())
        write_record(db,k,state);db.commit()

def start_mirror(desk):
    desk.retry=threading.Event()
    sid=os.getenv('LEDGER_SPREADSHEET_ID')
    desk.sync='Sheets offline'
    if not sid or not os.getenv('GOOGLE_APPLICATION_CREDENTIALS'):return
    def worker():
        while True:
            try:
                from google.oauth2.service_account import Credentials
                from google.auth.transport.requests import AuthorizedSession
                creds=Credentials.from_service_account_file(os.environ['GOOGLE_APPLICATION_CREDENTIALS'],scopes=['https://www.googleapis.com/auth/spreadsheets'])
                desk.collect()
                with getattr(desk,'cloud_gate',desk.lock),AuthorizedSession(creds) as client:
                    desk.collect()
                    managed=os.getenv('MANAGED_SHEETS')=='1'
                    key=('mirror:managed:' if managed else 'mirror:')+sid
                    with closing(desk.db()) as db:previous=stored(db,key)
                    if managed:
                        from register import publish
                        current=publish(desk,sid,client)
                    else:
                        sync_once(desk,sid,client)
                        with closing(desk.db()) as db:current=stored(db,key,{})
                    desk.sheet_meta=dict(updated=current.get('updated'),count=current.get('counts',{}).get('Payment Register',current.get('count',1))-1,
                        gid=current.get('ids',{}).get('Payment Register',current.get('id')),managed=managed)

                    if hasattr(desk,'cloud_gate'):
                        with closing(desk.db()) as db:
                            if previous!=stored(db,key):desk.persist()
                held=sum(x['status']=='verified' and x.get('assumed_currency',False) and not x.get('sample_inr') for x in desk.snapshot()['rows'])
                desk.sync='Sheets connected'+(f' · {held} currencies held' if held else '')
            except Exception as exc:
                desk.sync='Sheets paused · '+type(exc).__name__
                print('Sheet sync failed',type(exc).__name__,getattr(getattr(exc,'response',None),'status_code',None),flush=True)
            desk.retry.wait(60)
            desk.retry.clear()
    threading.Thread(target=worker,daemon=True).start()

