"""Blind second read of flagged source pages, with independent cache keys."""
import json,sys,getpass,os,time
from pathlib import Path
from reader import save,invoke,payload,sha,MODEL,preview_suffix,validate
from intelligence import identify,index,money,date,norm

def canonical(row):
    # Collapse redundant amount fields only when they agree with the printed side.
    r=row.copy()
    direction={'C':'credit','CR':'credit','CREDIT':'credit','D':'debit','DR':'debit','DEBIT':'debit'}.get(r['direction'].strip().upper())
    sides=[k for k in ('credit','debit') if r[k]]
    if not sides and direction and money(r['amount']):
        r[direction]=r['amount']
        sides=[direction]
    if len(sides)==1:
        side=sides[0]
        if direction==side:r['direction']=''
        if money(r[side]) and money(r['amount'])==money(r[side]):r['amount']=''
    return r

def compare(first,second,names):
    terms=index(names)
    issues=[];fixes=[]
    if len(first)!=len(second):
        return [dict(row=0,reason='row count differs',first=len(first),second=len(second))],[]
    for j,(a,b) in enumerate(zip(first,second),1):
        a,b=canonical(a),canonical(b)
        changed=[]
        for key in ('credit','debit','amount','net','balance','date','reference','currency','direction'):
            fn=money if key in ('credit','debit','amount','net') else date if key=='date' else norm
            if (fn(a[key]) or a[key])!=(fn(b[key]) or b[key]):changed.append(key)
        old,new=identify(a,terms),identify(b,terms)
        if changed or (old and new and old!=new):
            issues.append(dict(row=j,reason='conflicting readings',fields=changed or ['builder']))
        elif not old and new and a['reference'] and date(a['date']) and money(a['credit'] or a['amount']) and b['evidence']:
            from difflib import SequenceMatcher
            aliases=[norm(t) for x in names if x['builder']==new for t in x['bank_names']]
            if any(t in norm(b['evidence']) and any(SequenceMatcher(None,t,w).ratio()>=.94 for w in
                    (norm(a['payer']),norm(a['narration']))) for t in aliases):
                fixes.append(dict(row=j,builder=new,evidence=b['evidence']))
            else:issues.append(dict(row=j,reason='payer needs confirmation',suggestion=new))
        elif old and not new:
            issues.append(dict(row=j,reason='payer not confirmed'))
    return issues,fixes

def email_confirmation(body,reading,names):
    """Require a unique source table row matching the full credit, not just a similar name."""
    from mail_image import Layout,grid
    row=canonical(reading)
    ref=row['reference'].strip()
    payer=norm(row['payer'])
    builder=identify(row,index(names))
    if (not builder or len(ref)<8 or not date(row['date']) or not money(row['credit'])
        or row['debit'] or not payer or payer not in norm(row['evidence'])
        or payer not in norm(row['narration'])):return
    aliases={x['builder'] for x in names for alias in x['bank_names']
             if norm(alias).startswith(payer) and len(payer.split())>=2}
    if aliases!={builder}:return
    parser=Layout()
    matches=[]
    try:
        parser.feed(body);parser.close()
        for table in parser.blocks:
            if not isinstance(table,list) or not table:continue
            header,*lines=grid(table)
            columns=[norm(v) for v in header]
            for cells in lines:
                if ref not in cells:continue
                if len(set(columns))!=len(columns):return
                fields=dict(zip(columns,cells))
                matches.append(fields)
    except (ValueError,TypeError,IndexError,AttributeError):return
    if len(matches)!=1:return
    f=matches[0]
    def field(*labels):
        return next((f[k] for k in labels if k in f),'')
    if (field('REF','REFERENCE','CHQ REF NO')==ref and
        date(field('DATE','TXN DATE'))==date(row['date']) and
        money(field('CREDIT','DEPOSIT','DEPOSIT AMT'))==money(row['credit']) and
        not field('DEBIT','WITHDRAWAL') and
        (not field('CURRENCY') or norm(field('CURRENCY'))==norm(row['currency'])) and
        norm(field('PARTICULARS','DESCRIPTION','NARRATION'))==norm(row['narration'])):
        return builder

def corroborate(results,folder):
    # A second, different source must agree on both reads, including reference.
    pages=[]
    for t in results:
        if not t.get('cache'):continue
        report=json.loads((folder/t['report']).read_text())
        p=next(x for x in report['pages'] if x['sha256']==t['digest'] and x['meta']['part']==t['part'] and x['meta']['page']==t['page'])
        first=p['result']['rows']
        second=json.loads((folder.parent.parent/'verification_cache'/t['cache']).read_text())['rows']
        if len(first)==len(second):pages.append((t,first,second))
        for issue in t['issues'][:]:
            if issue['reason']!='payer needs confirmation':continue
            body=next((v for v in report['pages'] if v['meta']['part']==0 and v.get('format')=='text'),None)
            if not body:continue
            path=folder.parent.parent/'previews'/(body['sha256']+'.txt')
            if not path.exists() or sha(path.read_bytes())!=body['sha256']:continue
            r=second[issue['row']-1]
            builder=email_confirmation(path.read_text(),r,json.loads((folder/'native_aliases.json').read_text()))
            if builder and builder==issue['suggestion']:
                t['fixes'].append(dict(row=issue['row'],builder=builder,reference=r['reference'],
                    evidence=r['evidence'],email_digest=body['sha256'],basis='Exact email credit and second scan reading'))
                t['issues'].remove(issue)
    def signature(r):
        v=canonical(r)
        return (date(v['date']),norm(v['currency']),norm(v['account']),money(v['balance']),
                'credit' if v['credit'] else 'debit',money(v['credit'] or v['debit']))
    for t,first,second in pages:
        for issue in t['issues'][:]:
            if issue.get('fields')!=['reference']:continue
            idx=issue['row']-1
            a,b=first[idx],second[idx]
            sig=signature(a)
            if not all(sig) or signature(b)!=sig or len(a['reference'])<10:continue
            matches=[]
            for other,orig,recheck in pages:
                if other['source']==t['source'] or other['digest']==t['digest']:continue
                for j,(x,y) in enumerate(zip(orig,recheck),1):
                    if signature(x)==sig==signature(y):matches.append((other,j,x,y))
            if len(matches)!=1:continue
            other,j,x,y=matches[0]
            if x['reference']==y['reference']==a['reference'] and norm(x['narration'])==norm(a['narration']):
                t.setdefault('corroborated',[]).append(dict(row=idx+1,reference=a['reference'],alternate=b['reference'],source=other['source'],page=other['page'],source_row=j))
                t['issues'].remove(issue)

def retry_service(body,key,call=invoke,sleep=time.sleep):
    # invoke already makes four quick attempts. Space out two final attempts.
    try:
        return call(body,key)
    except RuntimeError as exc:
        if str(exc)!='Gemini HTTP 503':raise
    for delay in (45,90):
        print(f'Gemini HTTP 503. Retrying this page automatically in {delay} seconds.',flush=True)
        sleep(delay)
        try:
            return call(body,key,attempts=1)
        except RuntimeError as exc:
            if str(exc)!='Gemini HTTP 503' or delay==90:raise

def verification_request(meta,blob):
    body=payload(meta,blob)
    body['systemInstruction']['parts'][0]['text']+='\nVerification pass. Read every visible row in order. Check each payer spelling and reference character by character. Copy the visible payer and reference into evidence. Do not reconstruct obscured fields from totals.'
    return body,(sha((MODEL+json.dumps(body,sort_keys=True)).encode())+'.json')

def verify(folder,key,call=retry_service):
    tasks=json.loads((folder/'verification_queue.json').read_text())
    names=json.loads((folder/'native_aliases.json').read_text())
    prior=json.loads((folder/"verification.json").read_text()) if (folder/"verification.json").exists() else []
    results=[]
    for task in tasks:
        report=json.loads((folder/task['report']).read_text())
        p=next(x for x in report['pages'] if x['sha256']==task['digest'] and x['meta']['part']==task['part'] and x['meta']['page']==task['page'])
        blob=(folder.parent.parent/'previews'/(p['sha256']+preview_suffix(p['format']))).read_bytes()
        if sha(blob)!=task['digest']:raise ValueError('Preview changed')
        body,filename=verification_request(p['meta'],blob)
        path=folder.parent.parent/'verification_cache'/filename
        try:
            if path.exists():second=validate(json.loads(path.read_text()))
            elif key is None:
                previous=next((x for x in prior if x['digest']==task['digest'] and 'cache' not in x),None)
                raise RuntimeError(previous['issues'][0]['reason'] if previous else 'Verification pending')
            else:
                second,_=call(body,key);validate(second);save(path,second)
            issues,fixes=compare(p['result']['rows'],second['rows'],names)
            results.append(dict(**task,read_rows=len(second['rows']),issues=issues,fixes=fixes,warnings=second['warnings'],cache=path.name))
        except (RuntimeError,ValueError,KeyError) as e:
            results.append(dict(**task,issues=[dict(row=0,reason=str(e))],fixes=[]))
        latest=results[-1]
        label=('retry needed — '+latest['issues'][0]['reason'] if 'cache' not in latest else
               'empty — check source' if not latest['read_rows'] else f"{latest['read_rows']} rows read")
        print(task['source'],task['file'],task['page'],label,flush=True)
    corroborate(results,folder)
    for t in results:
        t['status']='retry' if 'cache' not in t else 'conflict' if t['issues'] else 'empty' if not t['read_rows'] else 'corroborated' if t.get('corroborated') else 'compared'
    save(folder/'verification.json',results)
    print('Empty readings:',sum(t['status']=='empty' for t in results))
    print('Pages requiring retry:',sum(t['status']=='retry' for t in results),'Remaining differences:',sum(len(t['issues']) for t in results if t['status']=='conflict'))
    from intelligence import run
    run(folder)
if __name__=='__main__':
    folder=Path(sys.argv[1]) if len(sys.argv)>1 else max(Path('data/gemini/runs').glob('*/verification_queue.json'),key=lambda p:p.stat().st_mtime).parent
    print('Verifying flagged source pages in',folder)
    key=os.getenv('GEMINI_API_KEY') or getpass.getpass('Gemini API key (hidden): ').strip()
    if not key:sys.exit('No key provided')
    verify(folder,key)

def supported_fix(folder,task,fix,names):
    """Require a fresh source check even when an earlier pass proposed a fix."""
    try:
        report=json.loads((folder/Path(task['report']).name).read_text())
        if report['name']!=task['source']:return False
        page=next(p for p in report['pages'] if p['sha256']==task['digest'] and
                  all(p['meta'][k]==task[k] for k in ('part','page')))
        root=folder.parent.parent
        blob=(root/'previews'/(page['sha256']+preview_suffix(page['format']))).read_bytes()
        if sha(blob)!=task['digest']:return False
        _,cache=verification_request(page['meta'],blob)
        if task.get('cache')!=cache:return False
        second=validate(json.loads((root/'verification_cache'/cache).read_text()))
        j=fix['row']-1
        if j<0 or len(second['rows'])!=len(page['result']['rows']):return False
        a=page['result']['rows'][j]
        b=second['rows'][j]
        if not fix['builder'] or not b['evidence'] or fix['evidence']!=b['evidence']:return False
        if a['issue'] or b['issue'] or not a['reference'] or a['reference']!=b['reference']:return False
        issues,_=compare([a],[b],names)
        if any(i['reason']!='payer needs confirmation' for i in issues):return False
        # A similar spelling in two model outputs is insufficient.
        body=next(p for p in report['pages'] if not p['meta']['page'] and p.get('format')=='text')
        text=(root/'previews'/(body['sha256']+'.txt')).read_bytes()
        return sha(text)==body['sha256'] and email_confirmation(text.decode(),b,names)==fix['builder']
    except (StopIteration,OSError,TypeError,KeyError,IndexError,ValueError):
        return False
