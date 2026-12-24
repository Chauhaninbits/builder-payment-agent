"""Local, single-operator payments desk. All source and review state stays in DESK_DATA."""
import os,sqlite3,threading,time,io,csv,json,re,tempfile,hashlib,datetime as dt
from pathlib import Path
from contextlib import closing
from reader import process,save,sha,CACHE_ONLY
import investigator
import currency_evidence
from resolution import eligible_pages,investigate
from intelligence import run,norm,money,date
from contextlib import redirect_stdout

def digest(obj):return sha(json.dumps(obj,sort_keys=True).encode())
def now():return dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
def read(p):return json.loads(p.read_text())
def write_record(db,k,data):db.execute('insert or replace into settings values (?,?)',(k,json.dumps(data)))
def stored(db,k,default=None):
    row=db.execute('select data from settings where id=?',(k,)).fetchone()
    return json.loads(row[0]) if row else default

def verification_gate(x,raw,alerts,required,checked):
    """Apply checks to an eligible credit after classification, reconciliation and deduplication."""
    if x['status']!='candidate':return
    page=f"{x['file']} p{x['page']}"
    row=page+' row '+str(x['row'])
    reason=''
    if not all(x[k] for k in ('builder','reference','amount','date','currency')) or not re.fullmatch('[A-Z]{3}',x['currency']):
        reason='Incomplete receipt'
    elif raw['debit'] or raw['direction'].upper() in ('D','DR','DEBIT'):
        reason='Conflicting payment direction'
    elif raw['issue'] and x['amount_status']!='derived':
        reason=raw['issue']
    elif required and not checked:
        reason='Second reading required'
    for where,msg in alerts:
        if where==row and re.search('differs|mismatch|switched|both amount|check advice|balance format',msg,re.I):
            reason=msg
        if where==page and re.search('printed .*observed|unclear control|missing rows|truncated',msg,re.I):
            if x['amount_status']=='visible_credit' and re.fullmatch(r'.+ credit (count|total): printed [0-9,.]+, observed [0-9,.]+',msg):continue
            reason=msg
    x.update(status='review' if reason else 'verified',reason=reason or x['reason'])

class Desk:
    def __init__(self,root):
        self.root=Path(root).resolve()
        self.path=self.root/'desk'
        self.path.mkdir(parents=True,exist_ok=True,mode=0o700)
        self.lock=threading.RLock()
        self.state=None
        self.serial=-1
        self.jobs={}
        self.agent_status="Offline"
        self.info='Local files'
        self.team=[]
        self.account_rules={}
        self.intake=''
        self.team_mode=bool(os.getenv('LEDGER_TEAM_CONFIG') or os.getenv('LEDGER_ADDON_CONFIG'))
        with closing(self.db()) as db:
            db.executescript("""
            create table if not exists settings(id text primary key,data text);
            create table if not exists sources(id text primary key, label text, report text, verification text, added text);
            create table if not exists deliveries(folder text,file_id text,employee text,source_hash text,received text,primary key(folder,file_id));
            create table if not exists events(seq integer primary key, stamp text, data text);
            """)
    def db(self):return sqlite3.connect(self.path/'desk.sqlite',timeout=20)
    def collect(self):
        with self.lock,closing(self.db()) as db,db:
            changed=False
            for mark in sorted((self.root/'runs').glob('*/decision_summary.json'),key=lambda p:p.stat().st_mtime_ns):
                folder=mark.parent
                token=str(mark.stat().st_mtime_ns)
                if stored(db,folder.name)==token:continue
                if not (folder/'effective_rows.json').exists():continue
                checks=read(folder/'verification.json') if (folder/'verification.json').exists() else []
                for file in sorted(p for p in folder.glob('*.json') if p.stem.isdigit()):
                    report=read(file)
                    if 'effective_rows' not in report:continue
                    source=report['name']
                    ver=[x for x in checks if x['source']==source]
                    old=db.execute('select verification,report from sources where id=?',(report['hash'],)).fetchone()
                    if old and (json.loads(old[0]) and not ver or report['status']=='partial' and json.loads(old[1])['status']!='partial'):continue
                    db.execute('insert into sources values (?,?,?,?,?) on conflict(id) do update set report=excluded.report,verification=excluded.verification',
                        (report['hash'],source,json.dumps(report),json.dumps(ver),now()))
                if not stored(db,'master') and (folder/'native_aliases.json').exists():
                    write_record(db,'master',read(folder/'native_aliases.json'))
                write_record(db,folder.name,token)
                changed=True
            if changed:self.state=None

    def ingest(self,name,data,key=None,call=None,retain_original=True,progress=lambda stage:None,actor=None):
        name=Path(name).name
        if Path(name).suffix.lower() not in ('.pdf','.png','.jpeg','.jpg','.eml') or not 0<len(data)<=16*1024**2:raise ValueError('Use an EML, PDF, PNG or JPEG up to 16 MiB.')
        progress('Checking for an existing upload')
        h=sha(data)
        with closing(self.db()) as db:
            old=db.execute('select report,verification from sources where id=?',(h,)).fetchone()
            if old and json.loads(old[0])['status']!='partial' and not any(t.get('status')=='retry' for t in json.loads(old[1])):return 'Already imported'
        progress('Reading the document and extracting payments')
        report=process(name,data,key or CACHE_ONLY,self.root/'cache',**({'call':call} if call else {}))
        if not key and any('cached response' in p.get('error','') for p in report['pages']):
            raise ValueError('This file needs the document reader. Ask an administrator to connect Gemini.')
        progress('Reviewing source evidence')
        verified=[]
        if key and not report.get('status')=='partial' and any(p['meta']['page'] for p in report['pages']):
            from verify import verify
            with tempfile.TemporaryDirectory(dir=self.path) as tmp,closing(self.db()) as db:
                folder=Path(tmp)
                save(folder/'001.json',report)
                save(folder/'effective_rows.json',report['effective_rows'])
                save(folder/'native_aliases.json',stored(db,'master',[]))
                run(folder,quiet=True,check_unknown=True)
                if read(folder/'verification_queue.json'):
                    verify(folder,key,**({'call':call} if call else {}))
                    verified=read(folder/'verification.json')
        with self.lock,closing(self.db()) as db,db:
            if not old and db.execute('select 1 from sources where id=?',(h,)).fetchone():return 'Already imported'
            progress('Saving source evidence')
            if actor:
                db.execute('insert or ignore into deliveries values (?,?,?,?,?)',('upload',h,actor,h,now()))
            if retain_original:
                (self.path/'originals').mkdir(exist_ok=True)
                (self.path/'originals'/h).write_bytes(data)
            db.execute('insert or replace into sources values (?,?,?,?,?)',(h,name,json.dumps(report),json.dumps(verified),now()))
            self.state=None
        if any(t['status']=='retry' for t in verified):return 'Partial verification — retry the file'
        return 'Imported' if report['status']!='partial' else 'Partial import — check documents and retry'
    def build(self,db):
        names=stored(db,'master',[])
        events=[json.loads(e) | dict(stamp=t) for t,e in db.execute('select stamp,data from events order by seq')]
        master=[dict(alias=a,builder=n['builder'],origin='Master') for n in names for a in n['bank_names']]
        mappings={};disabled={}
        actions={}
        for e in events:
            if e['action']=='map':mappings[norm(e['alias'])]=e;disabled.pop(norm(e['alias']),None)
            elif e['action']=='unmap':mappings.pop(norm(e['alias']),None);disabled[norm(e['alias'])]=e
            else:actions[e['id']]=e
        for n in names:
            n['bank_names']=[a for a in n['bank_names'] if norm(a) not in disabled and norm(a) not in mappings]
        directory={norm(e['alias']):dict(e,active=True) for e in master}
        for e in list(mappings.values())+list(disabled.values()):
            directory[norm(e['alias'])]=dict(alias=e['alias'],builder=e['builder'],origin='Reviewer',active=e['action']=='map')
        for e in mappings.values():
            if not any(n['builder']==e['builder'] for n in names):names.append(dict(builder=e['builder'],bank_names=[]))
        backed={}
        sample_approval={} if self.team_mode else stored(db,'sample_currency_versions',{})
        origins={}
        for h,person in db.execute('select distinct source_hash,employee from deliveries order by employee'):
            origins.setdefault(h,[]).append(person)
        bodies=[]
        inbox=[];alerts={};labels={};rows=[];tasks=[];docs=[];locations={};verified=[]
        with tempfile.TemporaryDirectory(dir=self.path) as tmp:
            folder=Path(tmp)
            for n,(h,label,js,v,stamp) in enumerate(db.execute('select * from sources order by rowid'),1):
                report=json.loads(js)
                eligible=set(eligible_pages(self.root,report,json.loads(v),names))
                name=h+'/'+label
                labels[name]=label
                for part,code in currency_evidence.statements(report).items():
                    backed[name,part]=code
                alerts[name]=report.get('alerts',[])
                entry=dict(source=name,label=label,employees=origins.get(h,[]),stamp=stamp,parts=[],count=len(report['effective_rows']),status=report['status'])
                inbox.append(entry)
                report['name']=name
                filename=f'{n:03}.json'
                save(folder/filename,report)
                for t in json.loads(v):verified.append(dict(t,source=name,report=filename))
                for item in report['effective_rows']:
                    r=dict(item,source=name)
                    if self.team_mode and self.account_rules:
                        code=self.account_rules.get((norm(r['bank']),r['account']))
                        if code:
                            if not r['currency'].strip():r.update(currency=code,currency_source='Account directory')
                            elif ('INR' if r['currency'].upper() in ('RS','RS.','₹') else r['currency'].upper())!=code:
                                r['currency_conflict']=True
                    if not r['currency'] and (name,r['part']) in backed:
                        r.update(currency=backed[name,r['part']],currency_source='Statement header · page 1')
                    if r['part'] in eligible and r['credit'] and r['amount_status']=='hold_statement':
                        r['amount_status']='visible_credit'
                    if not r['payer']:
                        match=re.fullmatch(r'NEFT-[A-Z0-9]+-([A-Z ]+(?:LLP|LTD|LIMITED))',r['narration'],re.I)
                        if match:r['payer']=match[1].strip()
                    r['printed_payer']=r['payer']
                    text=' '+norm(r['payer']+' '+r['narration'])+' '
                    matches=[m for k,m in mappings.items() if k==norm(r['payer']) or ' '+k+' ' in text]
                    if len(matches)==1:r['payer']=matches[0]['builder']
                    rows.append(r)
                for page in report['pages']:
                    meta=page['meta']
                    ref=page['sha256']
                    if page.get('format'):
                        from reader import preview_suffix
                        locations[ref]=ref+preview_suffix(page['format'])
                    if not meta['page'] and page.get('format'):
                        bodies.append(norm((self.root/'previews'/locations[ref]).read_text()))
                    notes=[f for f in report['statement_checks'] if f['digest']==ref]
                    count=len(page.get('result',{}).get('rows',[]))
                    entry['parts'].append(dict(**meta,preview=ref,count=count,format=page.get('format','error')))
                    if page.get('error') or any(f['status'] in ('hold_statement','request_clear_copy') for f in notes) or (meta['page'] and not count and not re.search('blank|terms and conditions',str(page.get('result',{})),re.I)):
                        docs.append(dict(id=h+':doc:'+str(meta['part'])+':'+str(meta['page']),source=label,file=meta['file'],page=meta['page'],preview=ref,notes=notes,
                            reason=page.get('error') or ('Statement mismatch' if count else 'No readable rows')))
            save(folder/'native_aliases.json',names)
            save(folder/'effective_rows.json',rows)
            save(folder/'verification.json',verified)
            out=run(folder,quiet=True)
            required={(t['source'],t['part'],t['page']) for t in read(folder/'verification_queue.json')}
            checked={(t['source'],t['part'],t['page']) for t in verified if t.get('status') in ('compared','corroborated','conflict') and t.get('cache')}
        blocked=set(actions)
        for x in out:
            k=(x['source'],x['part'],x['page'])
            if k in required and k not in checked:blocked.add(x['id'])
            if any((t['source'],t['part'],t['page'])==k and t.get('issues') for t in verified):blocked.add(x['id'])
        currency_evidence.linked_codes(out,{x['id']:r for x,r in zip(out,rows)},backed,blocked)
        for x,r in zip(out,rows):
            key=(x['source'],x['part'],x['page'])
            verification_gate(x,r,alerts[x['source']],key in required,key in checked)
            if x['amount_status']=='visible_credit' and x['status']=='verified':
                x['reason']='Visible credit verified · statement gap open'
            text=' '+norm(r['printed_payer']+' '+r['narration'])+' '
            if x['status']=='verified' and any(' '+k+' ' in text for k in disabled):
                x.update(status='review',reason='Inactive bank name')
            x.update(payer=r['printed_payer'],narration=r['narration'],evidence=r['evidence'],label=labels[x['source']],preview=Path(x['source_preview']).stem,
                     original=x['status'],issue=r['issue'])
            if r.get('currency_source'):x['currency_source']=r['currency_source']
            if r.get('currency_conflict') and x['status']=='verified':
                x.update(status='review',original='review',reason='Currency conflicts with account directory')
            if self.team_mode and x['status']=='verified' and x['assumed_currency']:
                x.update(status='review',original='review',reason='Currency confirmation required')
            x['version']=digest(x)
            x['second_read']=key in checked
            e=actions.get(x['id'])
            if e and e['action']!='reopen':
                if e['version']==x['version']:
                    x.update(e['changes']);x.update(status='verified' if e['action']=='approved' else e['action'],note=e['note'],reason='Reviewer correction' if e['action']=='approved' else 'Excluded by reviewer')
                elif x['status'] in ('verified','pending','review'):x.update(status='review',reason='Source or classification changed since review')
            if x['reason']=='Reviewer correction':x['assumed_currency']=False
            currency_evidence.allow_sample(x,sample_approval)
            if x['status']=='verified' and x['assumed_currency'] and not x.get('sample_inr'):
                x.update(status='review',original='review',reason='Currency confirmation required')
            x['employees']=origins.get(x['source'].split('/')[0],[])[:]
        if self.team_mode:
            # A forwarded receipt may be seen in several inboxes. Conflicting explicit
            # account evidence must not be silently dropped as a duplicate.
            byref={}
            for x in out:
                if x['status'] in ('verified','duplicate') and x['reference']:
                    byref.setdefault((x['reference'],x['date'],x['amount']),[]).append(x)
            for group in byref.values():
                if len({r['source'] for r in group})<2:continue
                accounts={r['account'] for r in group if re.fullmatch(r'[0-9]{8,20}',r['account'])}
                currencies={r['currency'] for r in group if not r['assumed_currency']}
                if len(accounts)>1 or len(currencies)>1:
                    for r in group:r.update(status='review',reason='Conflicting account or currency',linked='')
        targets={x['id']:x for x in out}
        for x in out:
            if x['status']!='duplicate':continue
            dest=targets.get(x['linked'])
            if dest:dest['employees']=sorted(set(dest['employees']+x['employees']))
        investigate(out,bodies)
        self.jobs=investigator.attach(out,list(directory.values()),lambda t:stored(db,'agent:'+t),
                                        lambda r:investigator.original_matches(db,self.root,r))
        for x in docs:
            x['version']=digest(x)
            e=actions.get(x['id'])
            x['note']=e['note'] if e else ''
            x['status']=e['action'] if e and e['version']==x['version'] and e['action']!='reopen' else 'open'
        self.locations=locations
        return dict(fingerprint=digest([out,docs,inbox,directory]),inbox=inbox,directory=list(directory.values()),rows=out,documents=docs,sources=len(labels),events=events[::-1],builders=sorted({n['builder'] for n in names}|{e['builder'] for e in mappings.values()}),
                    mappings=list(mappings.values()),revision=len(events),mode=self.info)
    def snapshot(self):
        with self.lock,closing(self.db()) as db:
            version=(db.execute('select count(*) from events').fetchone()[0],db.execute('select count(*),max(added) from sources').fetchone())
            if self.state is None or self.serial!=version:self.state=self.build(db);self.serial=version
            return dict(self.state,mode=self.info+(' · '+self.intake if self.intake else ''),agent_status=self.agent_status,team=self.team)
    def investigate_one(self,key,call=None):
        with self.lock:
            self.snapshot()
            if not self.jobs:
                self.agent_status='Up to date'
                return False
            token,payload=next(iter(self.jobs.items()))
            self.agent_status=f'Investigating · {len(self.jobs)} remaining'
        # Release the dashboard lock during the network request. Discard stale responses.
        answer=investigator.parse(call(payload,key) if call else investigator.request(payload,key,root=self.root))
        with self.lock,closing(self.db()) as db,db:
            self.snapshot()
            if token in self.jobs:
                write_record(db,'agent:'+token,answer)
                self.state=None
        return True

    def decide(self,body):
        with self.lock,closing(self.db()) as db,db:
            s=self.snapshot()
            if body.get('revision')!=s['revision']:raise ValueError('Review history changed. Refresh first.')
            action=body.get('action')
            note=body.get('note','').strip()
            if not note or len(note)>1000:raise ValueError('Enter a short reason for the audit history.')
            e=dict(action=action,note=note,actor=body.get('actor','Local'))
            if body.get('sheet_case'):e['sheet_case']=body['sheet_case']
            if action in ('map','unmap'):
                alias=body.get('alias','').strip()
                builder=body.get('builder','').strip()
                if len(norm(alias))<5 or not norm(builder) or max(len(alias),len(builder))>150:raise ValueError('Enter the full bank name and builder.')
                current=next((d for d in s['directory'] if norm(d['alias'])==norm(alias)),None)
                if current and current['active'] and builder!=current['builder'] and current['builder']!=body.get('previous'):
                    raise ValueError('Edit the existing relationship first.')
                if action=='unmap' and not current:raise ValueError('No matching directory entry.')
                if current:e['previous']=current['builder']
                e.update(alias=alias,builder=builder)
            else:
                x=next((x for x in s['rows']+s['documents'] if x['id']==body.get('id')),None)
                if not x or x['version']!=body.get('version'):raise ValueError('Record changed. Refresh first.')
                allowed=('requested','resolved','reopen') if 'notes' in x else ('approved','rejected','reopen')
                if action not in allowed:raise ValueError('Unsupported action')
                changes={}
                if action=='approved':
                    if x['original'] not in ('verified','pending','review') or x['amount_status']=='hold_statement':raise ValueError('Resolve the source conflict before approving.')
                    changes={k:str(body.get(k,'')).strip() for k in ('builder','reference','amount','date','currency')}
                    changes['currency']=changes['currency'].upper()
                    changes['amount']=money(changes['amount'])
                    try:dt.date.fromisoformat(changes['date'])
                    except ValueError:raise ValueError('Use a valid date.')
                    if not all(changes.values()) or not re.fullmatch('[A-Z]{3}',changes['currency']):raise ValueError('Provide a builder, reference, date, currency and positive amount.')
                    if any(y['id']!=x['id'] and y['status']=='verified' and all(norm(y[k])==norm(changes[k]) for k in ('reference','amount','currency','date')) for y in s['rows']):raise ValueError('A matching receipt already exists.')
                e.update(id=x['id'],version=x['version'],label=x.get('label',x.get('source')),changes=changes,
                         before={k:x.get(k) for k in ['status','reference','amount','currency','builder','date']})
            db.execute('insert into events(stamp,data) values (?,?)',(now(),json.dumps(e)))
            self.state=None

def receive_mail(desk,box,folder,key):
    """Read only messages in an explicitly selected mailbox. No flag writes."""
    import sqlite3
    result,meta=box.select('"'+folder+'"',readonly=True)
    if result!='OK':raise ValueError('Mailbox unavailable')
    epoch=box.response('UIDVALIDITY')[1][0]
    if not epoch:raise ValueError('Mailbox epoch unavailable')
    prefix='imap:'+digest([os.getenv('DESK_EMAIL'),folder,str(epoch)])
    code,items=box.uid('search',None,'ALL')
    if code!='OK':raise ValueError('Mail search failed')
    with closing(desk.db()) as db:
        todo=[uid for uid in items[0].split() if not stored(db,prefix+':'+uid.decode())]
        for uid in todo[:20]:
            code,parts=box.uid('fetch',uid,'(BODY.PEEK[]<0.16777217>)')
            if code!='OK':raise ValueError('Mail download failed')
            data=next(p[1] for p in parts if isinstance(p,tuple))
            if len(data)>16*1024**2:continue
            status=desk.ingest('Mail '+uid.decode()+'.eml',data,key)
            if not status.startswith('Partial'):
                write_record(db,prefix+':'+uid.decode(),True)
                db.commit()
                if hasattr(desk,'retry'):desk.retry.set()

def agent_worker(desk,key):
    retries=0
    while True:
        try:
            busy=desk.investigate_one(key)
            retries=0
            time.sleep(2 if busy else 15)
        except (ValueError,RuntimeError,OSError,sqlite3.Error):
            retries+=1
            desk.agent_status='Unavailable · evidence held for review'
            if retries>=3:return
            time.sleep(60*retries)

def watch(desk):
    import imaplib,ssl
    inbox=desk.root/'incoming'
    inbox.mkdir(exist_ok=True)
    seen={};next_poll=0
    while True:
        messages=[]
        try:
            desk.collect()
            key=os.getenv('GEMINI_API_KEY')
            if key:
                messages.append('Watching incoming folder')
                for file in sorted(inbox.iterdir()):
                    if file.is_symlink() or not file.is_file() or file.suffix.lower() not in ('.eml','.pdf','.png','.jpg','.jpeg'):continue
                    stamp=(file.stat().st_size,file.stat().st_mtime_ns)
                    if seen.get(file)==('done',stamp):continue
                    if seen.get(file)==('partial',stamp):messages.append('Partial import — re-upload to retry');continue
                    if seen.get(file)!=stamp:
                        seen[file]=stamp;continue
                    if stamp[0]>16*1024**2:messages.append('Oversized file in incoming');continue
                    status=desk.ingest(file.name,file.read_bytes(),key)
                    if status.startswith('Partial'):messages.append('Partial import in incoming');seen[file]=('partial',stamp)
                    else:seen[file]=('done',stamp)
                if all(os.getenv(k) for k in ('DESK_EMAIL','DESK_MAIL_PASSWORD','DESK_LABEL')):
                    label=os.environ['DESK_LABEL']
                    if not re.fullmatch(r'[A-Za-z0-9 _/-]+',label):raise ValueError('Invalid label')
                    if time.monotonic()>=next_poll:
                        with imaplib.IMAP4_SSL('imap.gmail.com',ssl_context=ssl.create_default_context(),timeout=25) as box:
                            box.login(os.environ['DESK_EMAIL'],os.environ['DESK_MAIL_PASSWORD'])
                            receive_mail(desk,box,label,key)
                        next_poll=time.monotonic()+90
                    messages.append('Gmail · '+label)
            else:messages.append('Local files · Gemini offline')
            desk.info=' · '.join(messages)
        except Exception as err:
            desk.info='Import paused · '+type(err).__name__+' · retrying in 60 seconds'
            time.sleep(50)
        time.sleep(10)

def csv_export(rows):
    stream=io.StringIO()
    fields='status builder date currency amount reference label file page row reason note currency_source assumed_currency'.split()
    writer=csv.DictWriter(stream,fieldnames=fields)
    writer.writeheader()
    for row in rows:
        if row['status']!='verified':continue
        values={k:str(row.get(k,'')) for k in fields}
        writer.writerow({k:"'"+v if v.lstrip().startswith(('=','+','-','@')) else v for k,v in values.items()})
    return stream.getvalue().encode('utf-8-sig')

