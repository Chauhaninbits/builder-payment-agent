from access import protect
"""Private evaluator entrypoint for one Render instance."""
import base64, os, secrets, tempfile, threading, time
from collections import deque
from cloud import Desk,connect,load_showcase as load,save_showcase as save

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
        def ingest(self,name,data,key=None,progress=lambda stage:None,actor=None):
            def process():
                result=super(HostedDesk,self).ingest(name,data,key,None,False,progress,actor)
                progress('Matching builders and reconciling payments')
                self.snapshot()
                progress('Saving to Supabase')
                return result
            return self.change(process)
        def decide(self,body):
            return self.change(super().decide,body)
        def collect(self):
            if self.failed:raise RuntimeError('Cloud save unconfirmed. Restart required.')
    d=HostedDesk(tempfile.mkdtemp())
    with connect(password) as db:d.version=load(db,d)
    d.shared=True
    os.environ['MANAGED_SHEETS']='1'
    d.info='Shared assignment · Supabase'
    rows=d.snapshot()['rows']
    print('Showcase ready',len(rows),'rows',sum(x['status']=='verified' for x in rows),'verified',len(d.snapshot()['builders']),'builders',flush=True)
    web.desk=d
    d.cloud_gate=gate
    start_mirror(d)
    from evaluate import run_once
    threading.Thread(target=run_once,daemon=True).start()
    if os.getenv('DEMO_GMAIL_OPT_IN')=='fictional-only' and os.getenv('DESK_LABEL')=='LedgerDemo' and all(os.getenv(k) for k in ('DESK_EMAIL','DESK_MAIL_PASSWORD','GEMINI_API_KEY')):
        from desk import watch
        threading.Thread(target=watch,args=(d,),daemon=True).start()
    return protect(web.application,os.environ['DEMO_PASSWORD'],d)

