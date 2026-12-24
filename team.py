"""Single operator worker for employee-owned, read-only Drive intake folders."""
import os,json,re,threading
from contextlib import closing
from pathlib import Path
from desk import now,sha

API='https://www.googleapis.com/drive/v3/files'
LIMIT=16*1024**2

def configuration(path):
    entries=json.loads(Path(path).read_text())
    if not isinstance(entries,dict) or not entries:raise ValueError('Set at least one employee folder')
    for person,folder in entries.items():
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9 _.-]{0,49}',person) or not isinstance(folder,str) or not re.fullmatch('[a-zA-Z0-9_-]{10,160}',folder):
            raise ValueError('Use a short staff ID and a Drive folder ID')
    if len(set(entries.values()))!=len(entries):raise ValueError('Use one folder per employee')
    return entries

def files(client,folder):
    params=dict(q=f"'{folder}' in parents and trashed=false and name contains 'gmail-'",
                fields='nextPageToken,files(id,name,size,version)',pageSize=100,orderBy='createdTime desc')
    while True:
        response=client.get(API,params=params,timeout=30)
        response.raise_for_status()
        result=response.json()
        for f in result.get('files',[]):
            if re.fullmatch(r'gmail-[A-Za-z0-9_-]{1,128}\.eml',f['name']) and re.fullmatch('[a-zA-Z0-9_-]+',f['id']):
                yield f
        if not result.get('nextPageToken'):return
        params['pageToken']=result['nextPageToken']

def collect_folder(desk,client,person,folder,key):
    done=failed=0
    meta=client.get(API+'/'+folder,params={'fields':'mimeType,trashed'},timeout=30)
    meta.raise_for_status()
    if meta.json().get('trashed') or meta.json().get('mimeType')!='application/vnd.google-apps.folder':
        raise ValueError('Invalid intake folder')
    with closing(desk.db()) as db:
        for f in files(client,folder):
            if done>=25:break
            if db.execute('select 1 from deliveries where folder=? and file_id=?',(folder,f['id'])).fetchone():continue
            try:
                if not 0<int(f['size'])<=LIMIT:raise ValueError('Invalid size')
                with client.get(API+'/'+f['id'],params={'alt':'media'},timeout=60,stream=True) as res:
                    res.raise_for_status()
                    raw=bytearray()
                    for block in res.iter_content(65536):
                        raw.extend(block)
                        if len(raw)>LIMIT:raise ValueError('Message too large')
                if len(raw)!=int(f['size']):raise ValueError('Incomplete download')
                status=desk.ingest(person+' '+f['name'],bytes(raw),key)
                if status.startswith('Partial'):raise ValueError('Incomplete import')
                with desk.lock,db:
                    db.execute('insert or ignore into deliveries values(?,?,?,?,?)',(folder,f['id'],person,sha(raw),now()))
                    desk.state=None
                done+=1
            except Exception:
                failed+=1
    return dict(employee=person,received=done,failed=failed,checked=now(),state='Retry needed' if failed else 'Connected')

def poll(desk,client,entries,key):
    results=[]
    for person,folder in entries.items():
        try:results.append(collect_folder(desk,client,person,folder,key))
        except Exception as exc:
            results.append(dict(employee=person,checked=now(),state='Paused · '+type(exc).__name__))
    desk.team=results

def secure_team(desk):
    """One team writer per data directory on macOS/Linux."""
    import fcntl
    path=desk.path/'team.lock'
    desk.team_lock=path.open('a')
    try:fcntl.flock(desk.team_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:raise SystemExit('A team collector is already running for this register.')
    if (desk.root/'runs').exists():raise SystemExit('Use a separate team data folder without sample batches.')
    if os.getenv('LEDGER_TEAM_CONFIG'):configuration(os.environ['LEDGER_TEAM_CONFIG'])
    if os.getenv('LEDGER_ACCOUNT_RULES'):desk.account_rules=account_rules(os.environ['LEDGER_ACCOUNT_RULES'])
    if os.getenv('LEDGER_BUILDERS'):seed_directory(desk,os.environ['LEDGER_BUILDERS'])

def start_team(desk):
    config=os.getenv('LEDGER_TEAM_CONFIG')
    if not config:return
    def worker():
        while True:
            try:
                from google.oauth2.service_account import Credentials
                from google.auth.transport.requests import AuthorizedSession
                entries=configuration(config)
                creds=Credentials.from_service_account_file(os.environ['GOOGLE_APPLICATION_CREDENTIALS'],
                          scopes=['https://www.googleapis.com/auth/drive.readonly'])
                with AuthorizedSession(creds) as client:poll(desk,client,entries,os.environ['GEMINI_API_KEY'])
            except Exception as exc:
                desk.team=[dict(employee='Team intake',state='Paused · '+type(exc).__name__)]
            threading.Event().wait(90)
    threading.Thread(target=worker,daemon=True).start()

def account_rules(path):
    """Only finance-approved, fully identified bank accounts may supply missing currency."""
    from intelligence import norm
    entries=json.loads(Path(path).read_text())
    rules={}
    for item in entries:
        identity=norm(item['bank']),item['account']
        currency=item['currency']
        if not identity[0] or not re.fullmatch('[0-9]{8,20}',identity[1]) or not re.fullmatch('[A-Z]{3}',currency) or identity in rules:
            raise ValueError('Invalid or duplicate account rule')
        rules[identity]=currency
    return rules

def seed_directory(desk,path):
    from desk import stored,write_record
    names=json.loads(Path(path).read_text())
    if not isinstance(names,list) or not names:raise ValueError('Missing trusted builder directory')
    for entry in names:
        if not isinstance(entry['builder'],str) or not entry['builder'].strip() or not isinstance(entry['bank_names'],list) or not all(isinstance(a,str) and a.strip() for a in entry['bank_names']):
            raise ValueError('Invalid builder directory')
    with closing(desk.db()) as db,db:
        if stored(db,'master') is None:write_record(db,'master',names)
