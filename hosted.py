"""Private evaluator entrypoint for one Render instance."""
import base64, os, secrets, tempfile, threading, time
from collections import deque
from cloud import Desk,connect,load,save

def protect(app,password):
    if len(password)<20:raise ValueError('Use a random evaluator password of at least 20 characters')
    expected=b'Basic '+base64.b64encode(('demo:'+password).encode())
    uploads=deque()
    lock=threading.Lock()
    def handle(env,start):
        path=env.get('PATH_INFO','')
        def reply(status,text,headers=()):
            start(status,[('Content-Type','application/json'),('Cache-Control','no-store'),*headers])
            return [('{"error":"'+text+'"}').encode()]
        if path=='/healthz':
            start('200 OK',[('Content-Type','text/plain')])
            return [b'OK']
        if not secrets.compare_digest(env.get('HTTP_AUTHORIZATION','').encode(),expected):
            return reply('401 Unauthorized','Sign in',[('WWW-Authenticate','Basic realm="Payment demo"')])
        method=env.get('REQUEST_METHOD')
        if method=='POST' and path in ('/api/import','/api/decision'):
            if env.get('HTTP_X_DESK')!='1' or env.get('HTTP_SEC_FETCH_SITE','same-origin')!='same-origin':
                return reply('403 Forbidden','Use the demo page')
            if path=='/api/import':
                with lock:
                    now=time.monotonic()
                    while uploads and now-uploads[0]>3600:uploads.popleft()
                    if len(uploads)>=20:return reply('429 Too Many Requests','Hourly demo upload limit reached')
                    uploads.append(now)
        elif method!='GET' or not (path in ('/','/api/state','/api/receipts.csv') or path.startswith('/api/source/')):
            return reply('404 Not Found','Unavailable')
        def secure(code,headers):
            return start(code,headers+[('X-Frame-Options','DENY'),('Referrer-Policy','no-referrer'),('X-Content-Type-Options','nosniff')])
        return app(env,secure)
    return handle

def create():
    import web
    from sheets_sync import start_mirror
    password=os.environ['SUPABASE_DB_PASSWORD']
    gate=threading.RLock()
    class HostedDesk(Desk):
        failed=False
        def persist(self):
            try:
                with connect(password) as db:
                    version=save(db,self,self.version)
                self.version=version
            except Exception:
                self.failed=True
                self.sync='Cloud save failed'
                raise RuntimeError('Save unconfirmed. Restart the service and check before retrying.') from None
        def change(self,fn,*args):
            with gate:
                if self.failed:raise RuntimeError('Cloud save paused. Restart required.')
                result=fn(*args)
                self.persist()
                return result
        def ingest(self,name,data,key=None):
            return self.change(super().ingest,name,data,key,None,False)
        def decide(self,body):
            return self.change(super().decide,body)
        def collect(self):
            if self.failed:raise RuntimeError('Cloud save unconfirmed. Restart required.')
    d=HostedDesk(tempfile.mkdtemp())
    with connect(password) as db:d.version=load(db,d)
    d.info='Private demo · Supabase'
    web.desk=d
    d.cloud_gate=gate
    start_mirror(d)
    return protect(web.application,os.environ['DEMO_PASSWORD'])
