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
        env=dict(PATH_INFO=path,HTTP_COOKIE=self.cookie,REQUEST_METHOD='GET' if body is None else 'POST',CONTENT_LENGTH=str(len(content)),HTTP_X_DESK='1',HTTP_X_FILENAME='sample.eml')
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
        self.call('/');self.assertEqual(self.code,303)
        self.call('/api/state');self.assertEqual(self.code,401)
        self.call('/login',dict(email='demo',password='bad'));self.assertEqual(self.code,401)
        self.login()
        self.assertEqual(self.call('/api/state')['role'],'evaluator')
        self.call('/logout',{},HTTP_SEC_FETCH_SITE='cross-site');self.assertEqual(self.code,403)
        self.call('/logout',{})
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
