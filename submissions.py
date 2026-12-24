"""Authenticated, upload-only Gmail intake. No mailbox tokens or dashboard access."""
import json,os,re,time,threading,sqlite3
from contextlib import closing
from pathlib import Path
from reader import sha
from desk import now

LIMIT=16*1024**2
TTL=24*3600

def verify(token,audience):
    from google.oauth2.id_token import verify_oauth2_token
    from google.auth.transport.requests import Request
    return verify_oauth2_token(token,Request(),audience)

def settings(path):
    cfg=json.loads(Path(path).read_text())
    if not cfg['audience'] or not cfg['staff']:raise ValueError('Missing intake settings')
    domain=cfg.get('domain','')
    personal=cfg.get('allow_personal_gmail') is True
    if not domain and not personal:raise ValueError('Configure a Workspace domain or enable named Gmail accounts')
    for email,person in cfg['staff'].items():
        if not re.fullmatch(r'[^@\s]+@[^@\s]+',email) or email.lower()!=email:
            raise ValueError('Use lower-case Google addresses')
        host=email.split('@')[1]
        if not ((host=='gmail.com' and personal) or (host!='gmail.com' and host==domain)) or not re.fullmatch('[A-Za-z0-9][A-Za-z0-9 ._-]{0,49}',person):
            raise ValueError('Invalid employee account or code')
    if len(set(cfg['staff'].values()))!=len(cfg['staff']):raise ValueError('Employee codes must be unique')
    return cfg

class Intake:
    def __init__(self,desk,config,verifier=verify):
        self.desk,self.config,self.verifier=desk,config,verifier
        with closing(desk.db()) as db:
            db.execute("""create table if not exists submissions(
                id text primary key, employee text, digest text, state text, raw blob,
                created integer, retry_at integer, attempts integer)""")

    def __call__(self,env,start):
        def reply(code,state):
            start(code,[('Content-Type','application/json'),('Cache-Control','no-store')])
            return [json.dumps(dict(state=state)).encode()]
        if env.get('PATH_INFO')!='/v1/submit' or env.get('REQUEST_METHOD')!='POST':
            return reply('404 Not Found','unavailable')
        auth=env.get('HTTP_AUTHORIZATION','')
        if not auth.startswith('Bearer ') or not auth[7:]:return reply('401 Unauthorized','unauthorized')
        try:
            cfg=settings(self.config)
            claims=self.verifier(auth[7:],cfg['audience'])
            email=claims['email'].lower()
            person=cfg['staff'].get(email)
            if email.endswith('@gmail.com'):
                trusted=cfg.get('allow_personal_gmail') is True and not claims.get('hd')
            else:
                trusted=bool(cfg.get('domain')) and claims.get('hd')==cfg['domain']
            if not person or claims.get('email_verified') is not True or not trusted or not claims.get('sub'):
                return reply('403 Forbidden','denied')
        except Exception:return reply('403 Forbidden','denied')
        mid=env.get('HTTP_X_MESSAGE_ID','')
        if not re.fullmatch('[a-zA-Z0-9_-]{1,128}',mid) or env.get('CONTENT_TYPE','').split(';')[0]!='message/rfc822':
            return reply('400 Bad Request','invalid')
        try:size=int(env.get('CONTENT_LENGTH') or 0)
        except ValueError:size=0
        if not 0<size<=LIMIT:return reply('413 Payload Too Large','size')
        raw=env['wsgi.input'].read(size)
        if len(raw)!=size or not (b'\r\n\r\n' in raw or b'\n\n' in raw):return reply('400 Bad Request','invalid')
        ticket=sha((claims['sub']+':'+mid).encode())
        digest=sha(raw)
        with closing(self.desk.db()) as db,db:
            db.execute('begin immediate')
            old=db.execute('select digest,state from submissions where id=?',(ticket,)).fetchone()
            if old and old[0]!=digest:return reply('409 Conflict','changed')
            if old and old[1]=='imported':return reply('200 OK','imported')
            if not old or old[1]=='expired':
                if db.execute("select count(*) from submissions where state='queued'").fetchone()[0]>=100:
                    return reply('503 Service Unavailable','busy')
                db.execute("insert or replace into submissions values(?,?,?,'queued',?,?,0,0)",
                           (ticket,person,digest,raw,int(time.time())))
        return reply('202 Accepted','queued')

    def process(self,key):
        stamp=int(time.time())
        with closing(self.desk.db()) as db:
            db.execute('pragma secure_delete=on')
            with db:
                db.execute("update submissions set raw=null,state='expired' where state='queued' and created<=?",(stamp-TTL,))
            job=db.execute("select id,employee,digest,raw,attempts from submissions where state='queued' and retry_at<=? order by created limit 1",(stamp,)).fetchone()
            if not job:return False
            ticket,person,digest,raw,attempt=job
            try:
                if sha(raw)!=digest:raise ValueError('Queue mismatch')
                status=self.desk.ingest(person+' '+ticket[:12]+'.eml',raw,key,retain_original=False)
                if status.startswith('Partial'):raise ValueError('Incomplete extraction')
            except Exception:
                with db:db.execute('update submissions set attempts=attempts+1,retry_at=? where id=?',
                                   (stamp+min(3600,60*2**min(attempt,6)),ticket))
                return True
            with self.desk.lock,db:
                db.execute('insert or ignore into deliveries values(?,?,?,?,?)',('gmail-addon',ticket,person,digest,now()))
                db.execute("update submissions set state='imported',raw=null where id=?",(ticket,))
                self.desk.state=None
            return True

def start_intake(desk):
    from wsgiref.simple_server import make_server
    path=os.environ['LEDGER_ADDON_CONFIG']
    settings(path)
    intake=Intake(desk,path)
    key=os.environ['GEMINI_API_KEY']
    server=make_server('127.0.0.1',int(os.getenv('LEDGER_INTAKE_PORT','8039')),intake)
    def worker():
        while True:
            try:
                more=intake.process(key)
                with closing(desk.db()) as db:
                    counts=dict(db.execute('select state,count(*) from submissions group by state'))
                desk.intake=f"Gmail button · {counts.get('queued',0)} queued · {counts.get('imported',0)} imported · {counts.get('expired',0)} expired"
                if not more:time.sleep(5)
            except sqlite3.Error:time.sleep(10)
    threading.Thread(target=worker,daemon=True).start()
    threading.Thread(target=server.serve_forever,daemon=True).start()
    print(f'Gmail intake on loopback port {server.server_port}. Only proxy POST /v1/submit over HTTPS.',flush=True)
