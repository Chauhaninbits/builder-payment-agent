import io,json,os,tempfile,threading,unittest
from pathlib import Path
from unittest.mock import patch
import web,access,register,cloud
from desk import Desk,write_record
from sheets_sync import matrix

class Workspace(unittest.TestCase):
    def setUp(self):
        self.folder=tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.d=Desk(self.folder.name)
        self.d.cloud_gate=threading.RLock()
        self.d.retry=threading.Event()
        with self.d.db() as db:write_record(db,'master',[dict(builder='Halcyra',bank_names=['Bluequarry Infratech LLP'])])
        self.app=access.protect(web.application,'x'*28,self.d)
        self.cookie=''
        self.email=Path('desk.html').read_text().split('function demoMail')[1].split('const content=`')[1].split('`;')[0].replace('${ref}','DEMO2612247319')
    def call(self,path,body=None,**kw):
        content=body if isinstance(body,bytes) else json.dumps(body).encode()
        env=dict(HTTP_X_WORKSPACE='evaluator',PATH_INFO=path,HTTP_COOKIE=self.cookie,REQUEST_METHOD='GET' if body is None else 'POST',CONTENT_LENGTH=str(len(content)),HTTP_X_DESK='1',HTTP_X_FILENAME='sample.eml')
        env['wsgi.input']=io.BytesIO(content)
        env.update(kw)
        def start(code,headers):
            self.code=int(code[:3])
            if 'Set-Cookie' in dict(headers):self.cookie=dict(headers)['Set-Cookie'].split(';')[0]
        result=b''.join(self.app(env,start))
        return json.loads(result) if result.startswith(b'{') else result
    def login(self):
        self.call('/login',dict(email='demo',password='x'*28))
        self.assertEqual(self.code,200)
    def test_sessions(self):

        self.call('/api/state');self.assertEqual(self.code,401)
        self.call('/login',dict(email='demo',password='bad'));self.assertEqual(self.code,401)
        self.login()
        self.assertEqual(self.call('/api/state')['role'],'evaluator')
        self.call('/api/logout',{},HTTP_SEC_FETCH_SITE='cross-site');self.assertEqual(self.code,403)
        self.call('/api/logout',{})
        self.call('/api/state');self.assertEqual(self.code,401)
    def test_sample(self):
        self.login()
        def upload(name):return self.call('/api/import',self.email.replace('${name}',name).encode())
        self.assertEqual(upload('first')['rows'][0]['status'],'verified')
        self.assertEqual(upload('first')['message'],'Already imported')
        self.assertEqual(upload('again')['rows'][0]['status'],'duplicate')
        s=self.call('/api/state')
        self.assertEqual(len(register.views(s)['Payment Register']),2)
        self.assertEqual(len(register.views(s)['Duplicate Log']),2)
        self.assertEqual(len(self.d.snapshot()['rows']),0)
        self.call('/api/reset',{})
        self.assertFalse(self.call('/api/state')['rows'])
    @patch.dict(os.environ,MANAGED_SHEETS='1',LEDGER_SPREADSHEET_ID='test')
    def test_review(self):
        self.d.ingest('test.eml',self.email.replace('BLUEQUARRY INFRATECH LLP','UNLISTED EXAMPLE LIMITED').encode())
        s=self.d.snapshot()
        x=s['rows'][0]
        self.assertEqual(len(register.views(s)['Action Required']),2)
        req={k:x[k] for k in ['id','version','reference','date','currency','amount']}
        req.update(revision=s['revision'],builder='Halcyra',action='approved',note='Confirmed payer',spreadsheet='test')
        register.review(self.d,req,'reviewer')
        with self.assertRaises(ValueError):register.review(self.d,req,'reviewer')
        with tempfile.TemporaryDirectory() as folder:
            saved=cloud.restore(Desk(folder),cloud.records(self.d),list(cloud.file_rows(self.d)))
        tabs=register.views(saved)
        self.assertEqual(len(tabs['Action Required']),1)
        self.assertEqual(tabs['Payment Register'][1][2],12500)
        self.assertEqual(tabs['Audit History'][1][1],'reviewer')
    def test_login_provider(self):
        with patch.dict(os.environ,SUPABASE_URL='https://example.invalid',SUPABASE_PUBLISHABLE_KEY='test',LEDGER_MEMBERS='{"a@example.invalid":"admin"}'),patch('access.provider') as auth:
            self.app=access.protect(web.application,'x'*28,self.d)
            auth.return_value={'user':dict(email='unknown@example.invalid',email_confirmed_at='today')}
            self.call('/login',dict(email='unknown@example.invalid',password='bad'))
            self.assertEqual(self.code,401)
            auth.return_value['user']['email']='a@example.invalid'
            self.call('/login',dict(email='a@example.invalid',password='sample'))
            self.assertEqual(self.code,200)
    def test_managed(self):
        from unittest.mock import MagicMock
        client=MagicMock()
        client.credentials.service_account_email='writer@example.invalid'
        client.get.return_value.json.return_value={'sheets':[]}
        state=register.publish(self.d,'test',client)
        self.assertEqual(len(state['ids']),5)
        self.assertEqual(client.post.call_count,1)
        with self.assertRaises(ValueError):register.publish(self.d,'test',client)
        self.assertEqual(client.post.call_count,1)
    def test_cross_workspace(self):
        self.login()
        self.call('/api/import',self.email.encode(),HTTP_X_WORKSPACE='admin')
        self.assertEqual(self.code,409)
        self.assertFalse(self.call('/api/state')['rows'])
        self.call('/api/decision',dict(action='map',builder='Fake'))
        self.assertEqual(self.code,403)
    @patch.dict(os.environ,MANAGED_SHEETS='1',LEDGER_SPREADSHEET_ID='test')
    def test_correction_and_rejection(self):
        self.d.ingest('test.eml',self.email.encode(),actor='employee')
        s=self.d.snapshot()
        x=s['rows'][0]
        self.assertEqual(x['employees'],['employee'])
        req={k:x[k] for k in ['id','version','reference','date','currency','builder']}
        req.update(amount='3000',revision=s['revision'],action='approved',note='Corrected',spreadsheet='test')
        register.review(self.d,req,'admin')
        s=self.d.snapshot()
        self.assertEqual(register.views(s)['Payment Register'][1][2],3000)
        req.update(action='rejected',revision=s['revision'],note='Not a builder payment')
        register.review(self.d,req,'admin')
        self.assertEqual(len(register.views(self.d.snapshot())['Payment Register']),1)
    def test_unauthenticated_sheet(self):
        self.call('/api/sheet-review',dict(action='approved'))
        self.assertEqual(self.code,403)
    def test_mirror_retry(self):
        from unittest.mock import MagicMock
        client=MagicMock()
        client.credentials.service_account_email='writer@example.invalid'
        client.get.return_value.json.return_value={'sheets':[]}
        client.post.return_value.raise_for_status.side_effect=RuntimeError('offline')
        with self.assertRaises(RuntimeError):register.publish(self.d,'test',client)
        client.post.return_value.raise_for_status.side_effect=None
        state=register.publish(self.d,'test',client)
        client.get.return_value.json.return_value={'sheets':[dict(properties=dict(title=k,sheetId=v,gridProperties=dict(rowCount=100,columnCount=20))) for k,v in state['ids'].items()]}
        register.publish(self.d,'test',client)
        self.assertEqual(client.post.call_count,2)
    def test_recovery(self):
        email='member@example.invalid'
        with patch.dict(os.environ,SUPABASE_URL='https://example.invalid',SUPABASE_PUBLISHABLE_KEY='test',LEDGER_MEMBERS=json.dumps({email:'admin'})),patch('access.provider') as auth:
            self.app=access.protect(web.application,'x'*28,self.d)
            self.call('/forgot',dict(email=email))
            self.assertIn('redirect_to=',auth.call_args.args[0])
            self.assertIn('code_challenge',auth.call_args.args[1])
            auth.return_value={'user':{'email':email},'access_token':'fixture'}
            self.call('/recovery',QUERY_STRING='code=fixture')
            self.assertEqual(self.code,303)
            self.assertEqual(self.call('/reset',dict(password='new example password'))['url'],'/login?changed=1')
            self.call('/reset',dict(password='new example password'))
            self.assertEqual(self.code,401)
    def test_direct_demo(self):
        self.call('/')
        self.assertEqual(self.code,200)
        s=self.call('/api/state')
        self.assertEqual(s['role'],'evaluator')
        self.assertFalse(s['sheet'])
        self.assertEqual(s['rows'],[])
        self.call('/api/import',self.email.encode())
        self.assertEqual(len(self.call('/api/state')['rows']),1)
        self.cookie=''
        self.call('/')
        self.assertEqual(self.call('/api/state')['rows'],[])
        self.call('/api/retry',{})
        self.assertEqual(self.code,404)
    def test_shared_demo(self):
        self.d.shared=True
        self.d.ingest('unknown.eml',self.email.replace('BLUEQUARRY INFRATECH LLP','UNKNOWN EXAMPLE').encode())
        with patch.object(web,'desk',self.d),patch.dict(os.environ,LEDGER_SPREADSHEET_ID='fictional'):
            self.call('/')
            s=self.call('/api/state')
            self.assertEqual(s['role'],'presenter')
            self.assertIn('fictional',s['sheet'])
            code=register.views(s)['Action Required'][1][0]
            args=[code,'Checked','Halcyra','','','','','APPROVE']
            self.assertEqual(register.accept_row(self.d,args),'Approved')
            self.assertEqual(register.accept_row(self.d,args),'Already recorded')
            self.assertEqual(self.call('/api/state')['rows'][0]['status'],'verified')
            self.cookie=''
            self.call('/')
            self.assertEqual(len(self.call('/api/state')['rows']),1)
            self.call('/api/reset',{})
            self.assertEqual(self.code,404)
