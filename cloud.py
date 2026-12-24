"""Single-worker evaluator. PostgreSQL is authoritative, SQLite is a disposable working copy."""
import os, re, json, base64, secrets, threading, tempfile, getpass, hashlib, time
from contextlib import closing
from pathlib import Path
from desk import Desk
from sheets_sync import matrix

HOST='aws-1-eu-west-1.pooler.supabase.com'
USER='postgres.aagivqmbqjabycjocieb'
def connect(password):
    import psycopg
    return psycopg.connect(host=HOST,dbname='postgres',user=USER,password=password,
        sslmode='verify-full',sslrootcert=str(Path(__file__).resolve().with_name('prod-ca-2021.crt')),connect_timeout=15)

TABLES=('settings','sources','deliveries','events')
def records(d):
    with closing(d.db()) as db:
        result={k:list(db.execute('select * from '+k+' order by rowid')) for k in TABLES}
    result['settings']=[r for r in result['settings'] if r[0] in ('master','sample_currency_versions') or r[0].startswith(('agent:','mirror:','imap:'))]
    return result

def assets(d):
    d.snapshot()
    names={'previews/'+f for f in d.locations.values()}
    names.update('verification_cache/'+p.name for p in (d.root/'verification_cache').glob('*.json'))
    if (d.root/'source_reviews.json').exists():names.add('source_reviews.json')
    return sorted(names)

def restore(d,tables,files):
    for name,blob,checksum in files:
        if not re.fullmatch(r'source_reviews\.json|(?:previews|verification_cache)/[0-9a-f]{64}\.(?:txt|png|jpg|jpeg|json)',name):raise ValueError('Invalid evidence path')
        if hashlib.sha256(blob).hexdigest()!=checksum:raise ValueError('Evidence checksum mismatch')
        dst=d.root/name
        dst.parent.mkdir(exist_ok=True)
        dst.write_bytes(blob)
    with closing(d.db()) as db,db:
        for k in TABLES:
            rows=tables[k]
            if rows:db.executemany('insert into '+k+' values ('+','.join('?'*len(rows[0]))+')',rows)
    return d.snapshot()

def file_rows(d,known=()):
    for name in assets(d):
        if name in known:continue
        blob=(d.root/name).read_bytes()
        yield name,blob,hashlib.sha256(blob).hexdigest()

def init(db):
    db.execute('create table if not exists ledger.evidence(path text primary key,content bytea not null,checksum text not null)')
    db.execute('alter table ledger.evidence enable row level security')
    db.execute('alter table ledger.sources add column if not exists position integer')
    db.execute('create table if not exists ledger.generation(id int primary key, version bigint not null)')
    db.execute('alter table ledger.generation enable row level security')
    db.execute('insert into ledger.generation values(1,0) on conflict do nothing')

def save(db,d,version,seed=False):
    if not db.execute('update ledger.generation set version=version+1 where id=1 and version=%s returning version',(version,)).fetchone():
        raise RuntimeError('Cloud register changed. Restart to refresh.')
    if seed and any(db.execute('select 1 from ledger.'+k+' limit 1').fetchone() for k in TABLES):
        raise RuntimeError('Destination contains records. Stopped without replacing them.')
    known={r[0] for r in db.execute('select path from ledger.evidence')}
    for row in file_rows(d,known):db.execute('insert into ledger.evidence values(%s,%s,%s)',row)
    with db.cursor() as c:
        for k,rows in records(d).items():
            if not rows:continue
            if k=='sources':rows=[(*r,i) for i,r in enumerate(rows)]
            conflict={'settings':'(id) do update set data=excluded.data',
                'sources':'(id) do update set report=excluded.report,verification=excluded.verification,position=excluded.position',
                'events':'do nothing','deliveries':'do nothing'}[k]
            c.executemany('insert into ledger.'+k+' values ('+','.join(['%s']*len(rows[0]))+') on conflict '+conflict,rows)
    return version+1

def load(db,d):
    version=db.execute('select version from ledger.generation where id=1 for share').fetchone()[0]
    if not version:raise RuntimeError('Seed the demo before starting.')
    tables={k:db.execute('select * from ledger.'+k).fetchall() for k in TABLES if k!='sources'}
    tables['sources']=db.execute('select id,label,report,verification,added from ledger.sources order by position').fetchall()
    with db.cursor(name='payment_files') as c:
        c.itersize=1
        restore(d,tables,c.execute('select path,content,checksum from ledger.evidence'))
    return version

def save_showcase(db,d,version,seed=False):
    if not db.execute('update showcase.generation set version=version+1 where id=1 and version=%s returning version',(version,)).fetchone():
        raise RuntimeError('Cloud register changed. Restart to refresh.')
    if seed and any(db.execute('select 1 from showcase.'+k+' limit 1').fetchone() for k in TABLES):
        raise RuntimeError('Destination contains records. Stopped without replacing them.')
    known={r[0] for r in db.execute('select path from showcase.evidence union select path from ledger.evidence')}
    for row in file_rows(d,known):db.execute('insert into showcase.evidence values(%s,%s,%s)',row)
    with db.cursor() as c:
        for k,rows in records(d).items():
            if not rows:continue
            if k=='sources':rows=[(*r,i) for i,r in enumerate(rows)]
            conflict={'settings':'(id) do update set data=excluded.data',
                'sources':'(id) do update set report=excluded.report,verification=excluded.verification,position=excluded.position',
                'events':'do nothing','deliveries':'do nothing'}[k]
            c.executemany('insert into showcase.'+k+' values ('+','.join(['%s']*len(rows[0]))+') on conflict '+conflict,rows)
    return version+1

def load_showcase(db,d):
    version=db.execute('select version from showcase.generation where id=1 for share').fetchone()[0]
    if not version:raise RuntimeError('Seed the demo before starting.')
    tables={k:db.execute('select * from showcase.'+k).fetchall() for k in TABLES if k!='sources'}
    tables['sources']=db.execute('select id,label,report,verification,added from showcase.sources order by position').fetchall()
    with db.cursor(name='payment_files') as c:
        c.itersize=1
        restore(d,tables,c.execute('select path,content,checksum from showcase.evidence union all select path,content,checksum from ledger.evidence'))
    return version

def migrate(local=False):
    d=Desk('data/gemini')
    before=d.snapshot()
    rows=records(d)
    rows['settings']=[r for r in rows['settings'] if not r[0].startswith('mirror:')]
    def check(copy):
        after=copy.snapshot()
        if before['rows']!=after['rows'] or list(matrix(before['rows']))!=list(matrix(after['rows'])) or before['documents']!=after['documents']:
            raise RuntimeError('Rebuilt register differs. Migration stopped.')
    with tempfile.TemporaryDirectory() as tmp:
        clean=Desk(tmp)
        restore(clean,rows,file_rows(d))
        check(clean)
        print('Local rebuild verified:',before['sources'],'sources,',len(before['rows']),'rows,',len(assets(clean)),'evidence files.')
        if local:return
        password=getpass.getpass('Supabase database password (hidden): ')
        with connect(password) as db,tempfile.TemporaryDirectory() as test:
            init(db)
            save(db,clean,0,True)
            copy=Desk(test)
            load(db,copy)
            check(copy)
        print('Supabase migration verified and committed.')

if __name__=='__main__':
    import sys
    migrate('--check' in sys.argv)

