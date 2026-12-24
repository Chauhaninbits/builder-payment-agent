import json,os
from pathlib import Path
from reader import process,MODEL

from desk import Desk,watch,csv_export,agent_worker
import threading,re
from urllib.parse import unquote

desk=Desk(os.getenv('DESK_DATA','data/gemini'))

def application(env,start):
    desk=env.get('ledger.desk',globals()['desk'])
    role=env.get('ledger.role','admin')
    sid='' if role=='evaluator' else os.getenv('LEDGER_SPREADSHEET_ID','')
    meta=getattr(desk,'sheet_meta',{})
    link='https://docs.google.com/spreadsheets/d/'+sid+'/edit#gid='+str(meta.get('gid') or 0) if sid else ''

    def send(code,value):
        data=value if isinstance(value,bytes) else json.dumps(value).encode()
        start(code,[('Content-Type','text/html; charset=utf-8' if isinstance(value,bytes) else 'application/json'),('Cache-Control','no-store'),('Content-Length',str(len(data)))])
        return [data]
    path=env.get('PATH_INFO')
    key=os.getenv('GEMINI_API_KEY')
    if path=='/':return send('200 OK',Path(__file__).with_name('desk.html').read_bytes())
    if path.startswith('/api/'):
        def binary(data,mime):
            start('200 OK',[('Content-Type',mime),('Cache-Control','no-store'),('X-Content-Type-Options','nosniff')])
            return [data]
        try:
            if path=='/api/state':
                desk.collect()
                return send('200 OK',dict(desk.snapshot(),shared=getattr(desk,'shared',False),practice=env.get('ledger.practice',False),profile=env.get('ledger.user','Local'),role=role,sheet=link,meta=meta,sync=getattr(desk,'sync','Sheets offline')))
            if path=='/api/receipts.csv':return binary(csv_export(desk.snapshot()['rows']),'text/csv; charset=utf-8')
            if path.startswith('/api/source/'):
                desk.snapshot()
                h=path.split('/')[-1]
                filename=desk.locations.get(h)
                if not filename or not re.fullmatch('[0-9a-f]{64}',h):raise ValueError('Unknown source')
                content=(desk.root/'previews'/filename).read_bytes()
                if filename.endswith('.txt'):
                    from mail_image import Layout,grid
                    text=content.decode()
                    blocks=[text]
                    if re.search(r'<(div|table|p|html|br)\b',text,re.I):
                        try:
                            parser=Layout();parser.feed(text);parser.close();parser.flush()
                            blocks=[b if isinstance(b,str) else grid(b) for b in parser.blocks] or blocks
                        except Exception:pass
                    return send('200 OK',dict(blocks=blocks))
                return binary(content,'image/png' if filename.endswith('.png') else 'image/jpeg')
            if env.get('REQUEST_METHOD')!='POST' or env.get('HTTP_X_DESK')!='1':return send('403 Forbidden',dict(error='Invalid request'))
            size=int(env.get('CONTENT_LENGTH','0'))
            if not 0<size<=16*1024**2:raise ValueError('Choose a nonempty file under 16 MiB.')
            raw=env['wsgi.input'].read(size)
            if path=='/api/import':
                progress=env.get('ledger.progress',lambda stage:None)
                message=desk.ingest(unquote(env.get('HTTP_X_FILENAME','')),raw,key,progress=progress,actor=env.get('ledger.user'))
                from desk import sha
                source=sha(raw)
                snap=desk.snapshot()
                rows=[x for x in snap['rows'] if x['source'].split('/')[0]==source]
                if hasattr(desk,'retry'):desk.retry.set()
                return send('200 OK',dict(message=message,source=source,rows=rows,issues=sum(x['id'].startswith(source+':') for x in snap['documents'])))
            if path=='/api/decision':
                body=json.loads(raw)
                body.pop('sheet_case',None)
                if role!='admin' and body.get('action') in ('map','unmap'):
                    return send('403 Forbidden',dict(error='Only admins can change the directory.'))
                desk.decide(dict(body,actor=env.get('ledger.user','Local')))
                if hasattr(desk,'retry'):desk.retry.set()
                return send('200 OK',dict(message='Decision saved'))
            return send('404 Not Found',dict(error='Unknown endpoint'))
        except ValueError as exc:return send('400 Bad Request',dict(error=str(exc)))
        except RuntimeError as exc:return send('503 Service Unavailable',dict(error=str(exc)))
        except Exception:return send('500 Internal Server Error',dict(error='Could not complete this operation. Check the source and server.'))
    if path=='/extractor':return send('200 OK',Path(__file__).with_name('index.html').read_bytes())
    if path=='/health':return send('200 OK',dict(model=MODEL,key_configured=bool(key)))
    if path!='/extract' or env.get('REQUEST_METHOD')!='POST':return send('404 Not Found',{})
    if not key:return send('503 Service Unavailable',dict(error='Gemini API key missing on server. No extraction performed.'))
    try:
        size=int(env.get('CONTENT_LENGTH') or 0)
        if not 0<size<=16*1024*1024:return send('413 Payload Too Large',dict(error='Choose a nonempty file up to 16 MiB.'))
        data=env['wsgi.input'].read(size)
        ext=env.get('HTTP_X_EXTENSION','pdf').lower()
        if ext not in ('pdf','png','jpg','jpeg','eml'):raise ValueError()
        result=process('upload.'+ext,data,key)
        return send('200 OK',result)
    except RuntimeError as e:return send('502 Bad Gateway',dict(error=str(e)))
    except Exception:return send('422 Unprocessable Entity',dict(error='Could not process this input. Check source format.'))
if __name__=='__main__':
    from wsgiref.simple_server import make_server
    from socketserver import ThreadingMixIn
    from wsgiref.simple_server import WSGIServer
    class Server(ThreadingMixIn,WSGIServer):
        daemon_threads=True
    port=int(os.getenv('DESK_PORT','8020'))
    try:server=make_server('127.0.0.1',port,application,server_class=Server)
    except OSError as exc:
        import errno
        if exc.errno!=errno.EADDRINUSE:raise
        server=make_server('127.0.0.1',0,application,server_class=Server)
    with server:
        print(f'Open http://127.0.0.1:{server.server_port} and leave this window running.',flush=True)
        from sheets_sync import start_mirror
        from team import start_team,secure_team
        if desk.team_mode:secure_team(desk)
        if os.getenv('LEDGER_ADDON_CONFIG'):
            from submissions import start_intake
            start_intake(desk)
        start_team(desk)
        start_mirror(desk)
        threading.Thread(target=watch,args=(desk,),daemon=True).start()
        if os.getenv('GEMINI_API_KEY') and os.getenv('DESK_INVESTIGATE')=='1':
            threading.Thread(target=agent_worker,args=(desk,os.environ['GEMINI_API_KEY']),daemon=True).start()
        server.serve_forever()

