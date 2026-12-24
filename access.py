"""Single-worker sessions. No provider tokens stored in browser storage."""
import os, time, secrets, json, base64, hashlib, threading
from pathlib import Path
from urllib.parse import urlencode, parse_qs
from http.cookies import SimpleCookie
from collections import deque

def members():
    return {email.lower():role for email,role in json.loads(os.getenv('LEDGER_MEMBERS','{}')).items()
            if role in ('admin','employee','evaluator')}

def provider(path,body,token=None):
    import requests
    headers={'apikey':os.environ['SUPABASE_PUBLISHABLE_KEY']}
    if path.startswith('recover?'):
        headers['Referer']=parse_qs(path.split('?')[1])['redirect_to'][0]
    if token:headers['Authorization']='Bearer '+token
    response=requests.request('PUT' if token else 'POST',os.environ['SUPABASE_URL'].rstrip('/')+'/auth/v1/'+path,
                              headers=headers,json=body,timeout=12)
    response.raise_for_status()
    return response.json() if response.content else {}

def read(env):
    size=int(env.get('CONTENT_LENGTH') or 0)
    if not 0<size<=16384:raise ValueError('Invalid request size')
    body=json.loads(env['wsgi.input'].read(size))
    if not isinstance(body,dict):raise ValueError('Invalid request')
    return body

def identity(token):
    from google.oauth2.id_token import verify_oauth2_token
    from google.auth.transport.requests import Request
    claims=verify_oauth2_token(token,Request(),os.environ['SHEETS_CLIENT_ID'])
    email=claims['email'].lower()
    if claims.get('email_verified') is not True or members().get(email) not in ('employee','admin'):
        raise ValueError('Access denied')
    return email

def protect(app,password,live):
    if len(password)<20:raise ValueError('Demo password too short')
    sessions={}
    lock=threading.RLock()
    attempts,uploads=deque(),deque()
    auth=bool(os.getenv('SUPABASE_PUBLISHABLE_KEY') and os.getenv('SUPABASE_URL'))
    google=auth and os.getenv('GOOGLE_LOGIN')=='1'
    origin=os.getenv('PUBLIC_ORIGIN','https://builder-payment-agent.onrender.com').rstrip('/')
    def limited(queue,count,seconds):
        with lock:
            t=time.monotonic()
            while queue and queue[0]<t-seconds:queue.popleft()
            if len(queue)>=count:return True
            queue.append(t)
    def handle(env,start):
        path=env['PATH_INFO']
        method=env['REQUEST_METHOD']
        headers=[('X-Frame-Options','DENY'),('Referrer-Policy','no-referrer'),('X-Content-Type-Options','nosniff')]
        def send(obj,status='200 OK',extra=(),mime='application/json'):
            start(status,headers+[('Content-Type',mime),('Cache-Control','no-store'),*extra])
            return [obj if isinstance(obj,bytes) else json.dumps(obj).encode()]
        def fail(msg,status='403 Forbidden'):return send({'error':msg},status)
        def redirect(url):return send({},'303 See Other',[('Location',url)])
        if path=='/evaluation' and method=='GET':
            return send(Path(__file__).with_name('evaluation.html').read_bytes(),mime='text/html; charset=utf-8')
        if path=='/healthz':return send(b'OK',mime='text/plain')
        cookie=SimpleCookie()
        try:cookie.load(env.get('HTTP_COOKIE',''))
        except Exception:return fail('Invalid session')
        key=cookie['__Host-ledger'].value if '__Host-ledger' in cookie else ''
        with lock:
            for k in list(sessions):
                if sessions[k]['expires']<=time.time():sessions.pop(k)
            session=sessions.get(key,{})
        def issue(values,ttl,remember=True,url='/'):
            sid=secrets.token_urlsafe(32)
            with lock:
                sessions.pop(key,None)
                sessions[sid]=dict(values,expires=time.time()+ttl)
            value='__Host-ledger='+sid+'; Secure; HttpOnly; Path=/; SameSite=Lax'
            if remember:value+='; Max-Age='+str(ttl)
            return send({'url':url},'303 See Other' if method=='GET' else '200 OK',
                        [('Set-Cookie',value),('Location',url)])
        if path=='/api/sheet-review' and method=='POST':
            try:
                user=identity(env.get('HTTP_AUTHORIZATION','').removeprefix('Bearer '))
            except Exception:return fail('Reviewer not authorised')
            try:
                from register import review
                return send(review(live,read(env),user))
            except ValueError as exc:return fail(str(exc),'409 Conflict')
            except Exception:return fail('Refresh the register before retrying.','503 Service Unavailable')
        if method=='POST' and (env.get('HTTP_X_DESK')!='1' or env.get('HTTP_SEC_FETCH_SITE','same-origin')!='same-origin'):
            return fail('Use the application')
        if path in ('/logout','/api/logout') and method=='POST':return issue({},0,url='/login')
        if path=='/recovery' and method=='GET':
            try:
                code=parse_qs(env.get('QUERY_STRING',''))['code'][0]
                email=session['recover_email']
                result=provider('token?grant_type=pkce',dict(auth_code=code,code_verifier=session['recover_verifier']))
                if result['user']['email'].lower()!=email or email not in members():raise ValueError()
                return issue(dict(reset_email=email,reset_token=result['access_token']),600,False,'/login?reset=1')
            except Exception:return redirect('/login?expired=1')
        if path=='/login' and method=='GET':
            page=Path(__file__).with_name('login.html').read_text()
            return send(page.replace('AUTH_ENABLED',json.dumps(auth)).replace('GOOGLE_ENABLED',json.dumps(google)).encode(),mime='text/html; charset=utf-8')
        if (path in ('/login','/forgot','/reset') and method=='POST') or (google and path in ('/google','/callback') and method=='GET'):
            if limited(attempts,35,60):return fail('Please wait a minute.','429 Too Many Requests')
            try:
                body=read(env) if method=='POST' else {}
                email=body.get('email','').strip().lower()
                pwd=body.get('password','')
                remember=body.get('remember') is True
                if path=='/login' and email=='demo' and os.getenv('DISABLE_DEMO')!='1':
                    if secrets.compare_digest(pwd.encode(),password.encode()):
                        return issue(dict(user='demo',role='evaluator'),28800,remember)
                    raise ValueError()
                if not auth:raise ValueError()
                if path=='/google':
                    verifier=secrets.token_urlsafe(48)
                    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
                    url=os.environ['SUPABASE_URL'].rstrip('/')+'/auth/v1/authorize?'+urlencode(dict(provider='google',
                        redirect_to=origin+'/callback',code_challenge=challenge,code_challenge_method='s256'))
                    return issue(dict(verifier=verifier),600,url=url)
                if path=='/callback':
                    result=provider('token?grant_type=pkce',dict(auth_code=parse_qs(env['QUERY_STRING'])['code'][0],code_verifier=session['verifier']))
                elif path=='/forgot':
                    verifier=secrets.token_urlsafe(48)
                    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
                    if email in members():
                        try:
                            provider('recover?'+urlencode(dict(redirect_to=origin+'/recovery')),
                                     dict(email=email,code_challenge=challenge,code_challenge_method='s256'))
                        except Exception:
                            return fail('Email delivery unavailable. Wait before trying again.','503 Service Unavailable')
                    return issue(dict(recover_email=email,recover_verifier=verifier),3600,False,url='/login?sent=1')
                elif path=='/reset':
                    email=session['reset_email']
                    if email not in members() or len(pwd)<12:raise ValueError()
                    provider('user',dict(password=pwd),session['reset_token'])
                    with lock:
                        for k in list(sessions):
                            if sessions[k].get('user')==email:sessions.pop(k)
                    return issue({},0,False,url='/login?changed=1')
                else:
                    result=provider('token?grant_type=password',dict(email=email,password=pwd))
                user=result['user']
                email=user['email'].lower()
                if not user.get('email_confirmed_at'):raise ValueError()
                return issue(dict(user=email,role=members()[email]),604800 if remember else 28800,remember)
            except Exception:
                if method=='GET':return redirect('/login?failed=1')
                return fail('Check your credentials and workspace access.','401 Unauthorized')
        if path=='/' and method=='GET' and not session and os.getenv('DISABLE_DEMO')!='1':
            with lock:
                if sum(v.get('guest',False) for v in sessions.values())>=100:
                    return fail('Practice workspaces are busy. Try again later.','503 Service Unavailable')
                sid=secrets.token_urlsafe(32)
                session=dict(user='demo',role='evaluator',guest=True,expires=time.time()+7200)
                sessions[sid]=session
                headers.append(('Set-Cookie','__Host-ledger='+sid+'; Secure; HttpOnly; Path=/; SameSite=Lax'))
        role=session.get('role')
        if not role or (session['user']!='demo' and members().get(session['user'])!=role):
            return redirect('/login') if path=='/' else fail('Sign in again','401 Unauthorized')
        if getattr(live,'shared',False) and role=='evaluator':
            role='presenter'
        if path=='/api/progress' and method=='GET':
            return send({'stage':session.get('stage','Receiving document')})
        if path=='/api/practice' and method=='POST' and role=='admin' and not getattr(live,'shared',False):
            return issue(dict(user=session['user'],role=role,practice=not session.get('practice')),28800,False)
        env['ledger.practice']=bool(session.get('practice'))
        if session.get('practice'):role='evaluator'
        if path in ('/api/import','/api/decision') and env.get('HTTP_X_WORKSPACE')!=role:
            return fail('Workspace changed. Refresh before continuing.','409 Conflict')
        if path=='/api/reset' and role=='evaluator' and method=='POST':
            if session.get('guest'):return issue({},0,False)
            return issue(dict(user=session['user'],role=session['role'],practice=session.get('practice')),28800,False)
        if method=='POST' and path=='/api/retry' and role=='admin':
            live.retry.set()
            return send({'message':'Sync requested'})
        if method=='POST' and path in ('/api/import','/api/decision'):
            if path=='/api/import' and limited(uploads,20,3600):return fail('Hourly upload limit reached','429 Too Many Requests')
        elif method!='GET' or not (path in ('/','/api/state','/api/receipts.csv') or path.startswith('/api/source/')):
            return fail('Unavailable','404 Not Found')
        if role=='evaluator' and path.startswith('/api/'):
            from sandbox import workspace
            with lock:env['ledger.desk']=workspace(session,live)
        if path=='/api/import':
            session['stage']='Receiving document'
            env['ledger.progress']=lambda text:session.update(stage=text)
        env['ledger.user']=session['user']
        env['ledger.role']=role
        return app(env,lambda code,more:start(code,more+headers))
    return handle
