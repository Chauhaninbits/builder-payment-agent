"""Managed, protected views. Edits are submitted separately with a version check."""
import os,json,re
from contextlib import closing
from desk import digest,now,stored,write_record

def views(s):
    from sheets_sync import matrix
    root=os.getenv('PUBLIC_ORIGIN','https://builder-payment-agent.onrender.com').rstrip('/')
    receipt=[['Date','Builder','Amount','Currency','Bank reference','Bank','Received by','Evidence','ID','Revision','Version']]
    queue=[['Case code','Source','Payer','Amount','Currency','Reference','Reason','Builder','Date','Evidence','ID','Revision','Version']]
    duplicates=[['Source','Reference','Amount','Currency','Original ID','Evidence']]
    exceptions=[['Source','Page','Issue','Details','Status','Evidence','ID','Revision','Version']]
    audit=[['Time','Reviewer','Decision','Source','Reason','Before','Changes','Record']]
    versions={x['id']:x['version'] for x in s['rows']}
    def evidence(id):return root+'/#record='+id
    for b,a,c,d,r,account,bank,label,page,row,reason,id,basis,by in list(matrix(s['rows']))[1:]:
        receipt.append([d,b,a,c,r,bank,by,evidence(id),id,s['revision'],versions[id]])
    for x in s['rows']:
        id=x['id']
        if x['status'] in ('review','pending'):
            queue.append([case_code(s,x),x['label'],x.get('payer'),x['amount'],'' if x.get('assumed_currency') else x['currency'],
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

def publish(d,sid,client):
    from sheets_sync import request_rows
    if not re.fullmatch('[A-Za-z0-9_-]+',sid):raise ValueError('Invalid workbook')
    s=d.snapshot()
    tabs=views(s)
    url='https://sheets.googleapis.com/v4/spreadsheets/'+sid
    key='mirror:managed:'+sid
    with closing(d.db()) as db:
        state=stored(db,key,{})
        res=client.get(url,params={'fields':'sheets(properties(sheetId,title,gridProperties))'},timeout=30)
        res.raise_for_status()
        props={i['properties']['title']:i['properties'] for i in res.json()['sheets']}
        shared=getattr(d,'shared',False)
        if shared and state:
            if props.get(FORM,{}).get('sheetId')!=state['ids'].get(FORM):raise ValueError('Input tab mismatch')
            submissions(d,client,url)
            tabs=views(d.snapshot())
        if shared:tabs[FORM]=[HEADERS]
        requests=[]
        ids={}
        used={v['sheetId'] for v in props.values()}
        for title,values in tabs.items():
            if state:
                if title not in props or props[title]['sheetId']!=state['ids'][title]:
                    raise ValueError('Managed tab missing or renamed')
                p=props[title]
            else:
                if title in props:raise ValueError('Existing tab name in use')
                num=max(used|{0})+1
                while num in used or num>=2147483647:
                    import secrets
                    num=secrets.randbelow(2147483646)+1
                used.add(num)
                p=dict(title=title,sheetId=num,gridProperties=dict(rowCount=max(len(values),1000 if title==FORM else 100),columnCount=20,frozenRowCount=1))
                requests.append({'addSheet':{'properties':p}})
                protection=dict(range=dict(sheetId=num),description='Ledger managed',warningOnly=False,editors={'users':[client.credentials.service_account_email]})
                if title==FORM:
                    protection['unprotectedRanges']=[dict(sheetId=num,startRowIndex=1,endRowIndex=1000,startColumnIndex=0,endColumnIndex=8)]
                    requests.append({'setDataValidation':dict(range=dict(sheetId=num,startRowIndex=1,startColumnIndex=7,endColumnIndex=8),rule=dict(condition=dict(type='ONE_OF_LIST',values=[dict(userEnteredValue=v) for v in ('APPROVE','REJECT')]),strict=True,showCustomUi=True))})
                    requests.append({'repeatCell':dict(range=dict(sheetId=num,startRowIndex=1,endColumnIndex=7),cell={'userEnteredFormat':{'numberFormat':dict(type='TEXT',pattern='@')}},fields='userEnteredFormat.numberFormat')})
                requests.append({'addProtectedRange':{'protectedRange':protection}})
            ids[title]=p['sheetId']
            requests.extend(request_rows(p,values,state.get('counts',{}).get(title,0))['requests'])
            if not state:
                requests.append({'repeatCell':dict(range=dict(sheetId=p['sheetId'],endRowIndex=1),cell={'userEnteredFormat':{'textFormat':{'bold':True},'backgroundColor':dict(red=.76,green=.93,blue=.9)}},fields='userEnteredFormat')})
                requests.append({'updateDimensionProperties':dict(range=dict(sheetId=p['sheetId'],dimension='COLUMNS',startIndex=0,endIndex=len(values[0])),properties=dict(pixelSize=175),fields='pixelSize')})
                if 'Revision' in values[0]:
                    requests.append({'updateDimensionProperties':dict(range=dict(sheetId=p['sheetId'],dimension='COLUMNS',startIndex=len(values[0])-3,endIndex=len(values[0])),properties=dict(hiddenByUser=True),fields='hiddenByUser')})
        fingerprint=digest(tabs)
        if state.get('hash')!=fingerprint:
            res=client.post(url+':batchUpdate',json={'requests':requests},timeout=45)
            res.raise_for_status()
            print('Sheets published', {k:len(v)-1 for k,v in tabs.items()},flush=True)
            state=dict(ids=ids,hash=fingerprint,counts={k:len(v) for k,v in tabs.items()},updated=now())
            write_record(db,key,state)
            db.commit()
        return state

FORM='Submit Decisions'
HEADERS=['Case code','Reason','Builder','Amount','Currency','Reference','Date (YYYY-MM-DD)','Decision','Result']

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

def submissions(d,client,url):
    from urllib.parse import quote
    resp=client.get(url+'/values/'+quote("'Submit Decisions'!A2:I1000",safe=''),params={'valueRenderOption':'FORMULA'},timeout=15)
    resp.raise_for_status()
    updates=[]
    for row,values in enumerate(resp.json().get('values',[]),2):
        if len(values)<8 or not values[7] or len(values)>8 and values[8]:continue
        result='Use plain text only' if any(str(v).startswith('=') for v in values) else accept_row(d,values)
        updates.append(dict(range=f"'Submit Decisions'!I{row}",values=[[result]]))
        if len(updates)>=10:break
    if updates:
        res=client.post(url+'/values:batchUpdate',json=dict(valueInputOption='RAW',data=updates),timeout=15)
        res.raise_for_status()
