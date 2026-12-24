"""Managed, protected views. Edits are submitted separately with a version check."""
import os,json,re
from contextlib import closing
from desk import digest,now,stored,write_record

def views(s):
    from sheets_sync import matrix
    root=os.getenv('PUBLIC_ORIGIN','https://builder-payment-agent.onrender.com').rstrip('/')
    receipt=[['Date','Builder','Amount','Currency','Bank reference','Bank','Received by','Evidence','ID','Revision','Version','Currency basis','Input group','Source email']]
    queue=[['Case code','Source','Payer','Amount','Currency','Reference','Reason','Builder','Date','Evidence','ID','Revision','Version']]
    duplicates=[['Source','Reference','Amount','Currency','Original ID','Evidence']]
    exceptions=[['Source','Page','Issue','Details','Status','Evidence','ID','Revision','Version']]
    audit=[['Time','Reviewer','Decision','Source','Reason','Before','Changes','Record']]
    versions={x['id']:x['version'] for x in s['rows']}
    def evidence(id):return root+'/#record='+id
    for b,a,c,d,r,account,bank,label,page,row,reason,id,basis,by in list(matrix(s['rows']))[1:]:
        receipt.append([d,b,a,c,r,bank,by,evidence(id),id,s['revision'],versions[id],basis,'Assignment' if re.fullmatch(r'TEST_(?:0[1-9]|1[0-9]|20)/original[.]eml',label) else 'Demo upload',label])
    for x in s['rows']:
        id=x['id']
        if x['status'] in ('review','pending'):
            queue.append([case_code(s,x),x['label'],x.get('payer') or x.get('narration'),x['amount'],'' if x.get('assumed_currency') else x['currency'],
                          x['reference'],x['reason'],x['builder'],x['date'],evidence(id),id,s['revision'],x['version']])
        if x['status']=='duplicate':
            duplicates.append([x['label'],x['reference'],x['amount'],x['currency'],x.get('linked'),evidence(id)])
    for x in s['documents']:
        if x['status']!='resolved':
            exceptions.append([x['source'],x['page'],x['reason'],' '.join(str(n.get('basis','')) for n in x['notes']),
                               x['status'],evidence(x['id']),x['id'],s['revision'],x['version']])
    for e in s['events']:
        audit.append([e['stamp'],e.get('actor','Legacy'),e['action'],e.get('label',e.get('alias')),e['note'],
                      json.dumps(e.get('before',{})),json.dumps(e.get('changes',e.get('builder',''))),e.get('id')])
    return dict(zip(['Payment Register','Action Required','Document Exceptions','Duplicate Log','Audit History'],
                    [receipt,queue,exceptions,duplicates,audit]))

def review(d,body,email):
    if body.get('spreadsheet')!=os.environ.get('LEDGER_SPREADSHEET_ID') or os.getenv('MANAGED_SHEETS')!='1':
        raise ValueError('Wrong workbook or managed tabs disabled')
    with d.cloud_gate:
        s=d.snapshot()
        x=next((r for r in s['rows']+s['documents'] if r['id']==body.get('id')),None)
        if not x or s['revision']!=body.get('revision') or x['version']!=body.get('version'):
            raise ValueError('Record changed. Refresh and select it again.')
        actions=('resolved','requested') if 'notes' in x else ('approved','rejected')
        if body.get('action') not in actions:raise ValueError('Unsupported decision')
        if body['action']=='approved' and body.get('builder') not in s['builders']:
            raise ValueError('Choose a builder in the directory')
        d.decide(dict(body,actor=email))
        d.retry.set()
        return {'message':'Decision saved. The register will refresh automatically.'}

def case_code(s,x):
    event=next((e for e in s['events'] if e.get('id')==x['id']),None)
    return 'C-'+digest([x['id'],x['version'],x['status'],event])[:12].upper()

def accept_row(d,values):
    code,note,builder,amount,currency,reference,date,decision=[str(v).strip() for v in values[:8]]
    if not note:return 'Reason required. Submit on a new row.'
    if decision not in ('APPROVE','REJECT'):return 'Use APPROVE or REJECT.'
    s=d.snapshot()
    if any(e.get('sheet_case')==code for e in s['events']):return 'Already recorded'
    match=[x for x in s['rows'] if x['status'] in ('review','pending') and case_code(s,x)==code]
    if len(match)!=1:return 'Case changed or missing. Copy the current code.'
    x=match[0]
    body=dict(action='approved' if decision=='APPROVE' else 'rejected',id=x['id'],version=x['version'],
              revision=s['revision'],note=note,builder=builder or x['builder'],reference=reference or x['reference'],
              date=date or x['date'],amount=amount or x['amount'],currency=currency or ('' if x.get('assumed_currency') else x['currency']),
              actor='Google Sheets',sheet_case=code)
    if decision=='APPROVE' and body['builder'] not in s['builders']:return 'Use an exact builder name from the directory.'
    try:d.decide(body)
    except ValueError as exc:return str(exc)
    return 'Approved' if decision=='APPROVE' else 'Rejected'


QUEUE='Action Required'
SUMMARY='Summary'
EDIT=['Reason for decision','Correct builder','Amount override','Currency override','Reference override','Date YYYY-MM-DD','Decision']
def summary(s,tabs):
    from decimal import Decimal
    from collections import defaultdict
    sums=defaultdict(Decimal)
    by_builder=defaultdict(Decimal)
    for r in tabs['Payment Register'][1:]:
        sums[r[3]]+=Decimal(str(r[2]))
        by_builder[r[1],r[3]]+=Decimal(str(r[2]))
    return [['Builder collections','Count / currency','Amount'],['Verified payments',len(tabs['Payment Register'])-1],
            ['Needs review',sum(x['status']=='review' for x in s['rows'])],
            ['Pending',sum(x['status']=='pending' for x in s['rows'])],
            ['Duplicates',len(tabs['Duplicate Log'])-1],['Open document issues',len(tabs['Document Exceptions'])-1],
            ['Updated UTC',now()[:19].replace('T',' ')],['Currency totals','Currency','Amount']]+[
            ['All builders',k,float(v)] for k,v in sorted(sums.items())]+[['Builder','Currency','Amount']]+[
            [b,c,float(v)] for (b,c),v in sorted(by_builder.items())]

def align(queue,existing,events):
    pending={r[0]:r for r in queue[1:]}
    closed={e.get('sheet_case'):e['action'].capitalize() for e in events if e.get('sheet_case')}
    rows=[queue[0]];retired=[]
    for i,old in enumerate(existing,1):
        if not old or not old[0] or len(old)<13:raise ValueError('Incomplete review identifier')
        if old[0] in pending:
            row=pending.pop(old[0])
            if old[10]!=row[10] or old[12]!=row[12]:raise ValueError('Review identity mismatch')
            rows.append(row)
        else:
            old[9]=os.getenv('PUBLIC_ORIGIN','https://builder-payment-agent.onrender.com').rstrip('/')+'/#record='+old[10]
            rows.append(old[:13]);retired.append((i,closed.get(old[0],'Closed · see register')))
    rows.extend(pending.values())
    return rows,retired

def publish(d,sid,client):
    from sheets_sync import request_rows
    if not re.fullmatch('[A-Za-z0-9_-]+',sid):raise ValueError('Invalid workbook')
    url='https://sheets.googleapis.com/v4/spreadsheets/'+sid
    key='mirror:managed:'+sid
    with closing(d.db()) as db:
        state=stored(db,key,{})
        ids=state['ids']
        res=client.get(url,params={'fields':'sheets(properties(sheetId,title,gridProperties))'},timeout=25)
        res.raise_for_status()
        props={p['properties']['title']:p['properties'] for p in res.json()['sheets']}
        for title in [*views(d.snapshot()),SUMMARY]:
            if props[title]['sheetId']!=ids.get(title,686971571 if title==SUMMARY else -1):raise ValueError('Wrong managed tab')
        ids[SUMMARY]=props[SUMMARY]['sheetId']
        res=client.get(url+"/values/%27Action%20Required%27%21A2%3AU",params={'valueRenderOption':'FORMULA'},timeout=25)
        res.raise_for_status()
        existing=res.json().get('values',[])
        existing=[r+['']*(21-len(r)) for r in existing]
        if len({r[0] for r in existing})!=len(existing):raise ValueError('Repeated case code')
        statuses={}
        for i,r in enumerate(existing,1):
            if not r[19] and r[20] and r[20] not in ('Approved','Rejected','Already recorded','Closed · see register'):statuses[i]=''
            if not r[19] or r[20] in ('Approved','Rejected','Already recorded','Closed · see register'):continue
            if any(str(v).startswith('=') for v in r[13:20]):msg='Use plain text only'
            else:msg=accept_row(d,[r[0],*r[13:20]])
            msg=msg.replace(' Submit on a new row.','')
            if msg!=r[20]:statuses[i]=msg
            if len(statuses)>=10:break
        s=d.snapshot();tabs=views(s)
        fingerprint=digest([tabs,'inline-v1'])
        if state.get('hash')==fingerprint and not statuses:return state
        tabs[SUMMARY]=summary(s,tabs)
        tabs[QUEUE],retired=align(tabs[QUEUE],existing,s['events'])
        req=[]
        for title,rows in tabs.items():
            p=props[title]
            if title==QUEUE and len(rows)>p['gridProperties']['rowCount']:raise ValueError('Extend review grid')
            ops=request_rows(p,rows,state.get('counts',{}).get(title,0))['requests']
            if title==SUMMARY:
                receipts=tabs['Payment Register'][1:]
                assignment=sum(r[12]=='Assignment' for r in receipts)
                split=[['Verified by input group','Receipts'],['Assignment',assignment],['Demo upload',len(receipts)-assignment]]
                req.append({'updateCells':dict(start=dict(sheetId=p['sheetId'],rowIndex=12,columnIndex=4),
                    rows=[dict(values=[dict(userEnteredValue={'numberValue':v} if isinstance(v,int) else {'stringValue':v}) for v in row]) for row in split],fields='userEnteredValue')})
            if 'Evidence' in rows[0]:
                col=rows[0].index('Evidence')
                write=ops[-1]['updateCells']
                write['fields']+=',userEnteredFormat.textFormat.link'
                for cells,src in zip(write['rows'][1:],rows[1:]):
                    cell=cells['values'][col]
                    cell['userEnteredValue']={'stringValue':'View source'}
                    cell['userEnteredFormat']={'textFormat':{'link':{'uri':src[col]}}}
            req.extend(ops)
        q=ids[QUEUE]
        for i,final in retired:
            statuses[i]=final
            req.append({'updateDimensionProperties':dict(range=dict(sheetId=q,dimension='ROWS',startIndex=i,endIndex=i+1),properties={'hiddenByUser':True},fields='hiddenByUser')})
        for i,msg in statuses.items():
            req.append({'updateCells':dict(start=dict(sheetId=q,rowIndex=i,columnIndex=20),rows=[dict(values=[dict(userEnteredValue={'stringValue':msg})])],fields='userEnteredValue')})
        resp=client.post(url+':batchUpdate',json={'requests':req},timeout=45)
        if resp.status_code!=200:print('Workbook update failed',resp.status_code,flush=True)
        resp.raise_for_status()
        state=dict(ids=ids,hash=fingerprint,counts={t:len(r) for t,r in tabs.items()},updated=now())
        write_record(db,key,state);db.commit()
        return state
