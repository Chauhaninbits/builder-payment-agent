"""Run with python -m unittest test_release. No external services needed."""
from contextlib import closing
from tempfile import TemporaryDirectory
import unittest
from desk import Desk,write_record,receive_mail
from evaluate import fixture,MASTER
from register import align,views,accept_row
from access import protect

class Release(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Desk(tmp.name)
        with closing(self.d.db()) as db,db:write_record(db,'master',MASTER)
    def test_mail(self):
        class Mailbox:
            count=0
            def select(box,name,readonly):
                self.assertTrue(readonly)
                self.assertEqual(name,'"LedgerDemo"')
                return 'OK',[]
            def response(box,k):return k,[b'123']
            def uid(box,op,*args):
                if op=='search':return 'OK',[b'17']
                self.assertIn('BODY.PEEK',args[-1])
                box.count+=1
                return 'OK',[(None,fixture(2)[2])]
        box=Mailbox()
        for i in range(2):receive_mail(self.d,box,'LedgerDemo',None)
        self.assertEqual(box.count,1)
        self.assertEqual([r['status'] for r in self.d.snapshot()['rows']],['verified'])
    def test_sheet(self):
        for n in (81,83):self.d.ingest('test.eml',fixture(n)[2])
        queue=views(self.d.snapshot())['Action Required']
        original=queue[2].copy()
        submit=[queue[1][0],'Fixture confirms Juniper Homes','Juniper Homes','','','','','APPROVE']
        self.assertEqual(accept_row(self.d,submit),'Approved')
        self.assertEqual(accept_row(self.d,submit),'Already recorded')
        s=self.d.snapshot()
        rows,retired=align(views(s)['Action Required'],queue[1:],s['events'])
        self.assertEqual(retired,[(1,'Approved')])
        self.assertEqual(rows[2][0],original[0])
        self.assertEqual(len(views(s)['Payment Register']),2)
    def test_match_context(self):
        def statement(n,subject):
            headers,body=fixture(16)[2].decode().split('<tr><td>')
            line=body.split('</table>')[0]
            content=''.join('<tr><td>'+line.replace('JV2026110016',ref) for ref in ['046450','JV1234560001','JV1234560002','JV1234560003'][:n])
            return (headers.replace('Bank summary',subject).replace('<table>','<p>North Bank</p><table>')+content+'</table>').encode()
        for n,expected in [(4,['verified','duplicate']),(1,['review','review'])]:
            with TemporaryDirectory() as tmp:
                d=Desk(tmp)
                with closing(d.db()) as db,db:write_record(db,'master',MASTER)
                for subject in ('Original','Forwarded'):d.ingest('test.eml',statement(n,subject))
                self.assertEqual([r['status'] for r in d.snapshot()['rows'] if r['reference']=='046450'],expected)
    def test_report(self):
        app=protect(None,'x'*30,None)
        out=[]
        page=app({'PATH_INFO':'/evaluation','REQUEST_METHOD':'GET'},lambda s,h:out.append(s))
        self.assertEqual(out,['200 OK'])
        self.assertIn(b'controlled tests',page[0])
