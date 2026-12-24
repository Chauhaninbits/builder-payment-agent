"""Phase 4. Rebuild decisions from effective evidence, never from previous manual review files."""
import csv,json,re,sys
from collections import Counter,defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from reader import number,save

def norm(s):
    return ' '.join(re.findall('[A-Z0-9]+',s.upper()))

def money(s):
    v=re.sub(r'^(?:RS\.?|INR)\s*','',s.upper().strip()).removesuffix('/-').strip()
    m=re.fullmatch(r'([\d,.]+)\s*(L|LAKH|CR|CRORE)?',v)
    if not m:return ''
    try:n=number(m[1])*{None:1,'L':100000,'LAKH':100000,'CR':10000000,'CRORE':10000000}[m[2]]
    except ValueError:return ''
    return f'{n:.2f}' if n>0 else ''

def date(s):
    s=re.sub(r'[. /-]','',s.strip())
    for fmt in {6:['%d%m%y'],7:['%d%b%y'],8:['%d%m%Y'],9:['%d%b%Y']}.get(len(s),[]):
        try:return datetime.strptime(s,fmt).date().isoformat()
        except ValueError:pass
    return ''

def index(names):
    terms=defaultdict(set)
    for x in names:
        for phrase in [x['builder']]+x['bank_names']:
            key=norm(phrase)
            if not key:continue
            terms[key].add(x['builder'])
            if len(key.split()[0])>=5:terms[key.split()[0]].add(x['builder'])
    return {k:next(iter(v)) for k,v in terms.items() if len(v)==1}

def identify(r,terms):
    text=' '+norm(r['payer']+' '+r['narration'])+' '
    matched={v for k,v in terms.items() if ' '+k+' ' in text}
    return next(iter(matched)) if len(matched)==1 else ''

def decision(x,state,reason,linked=''):
    x.update(status=state,reason=reason,linked=linked)

def classify(r,terms):
    text=' '.join(r[k] for k in ('narration','issue','evidence')).lower()
    debit=bool(r['debit']) or r['direction'].upper() in ('D','DR','DEBIT')
    value=money(r['credit'] or r['debit'] or r['net'] or r['amount'])
    ref=''.join(r['reference'].upper().split())
    currency=r['currency'].upper()
    x=dict(id=f"{r['source'].split('/')[0]}:{r['part']}:{r['page']}:{r['row']}",source=r['source'],
           file=r['file'],part=r['part'],page=r['page'],row=r['row'],builder=identify(r,terms),
           date=date(r['date']),reference=ref,amount=value,currency='INR' if currency in ('','RS.','RS','₹') else currency,
           assumed_currency=not currency,bank=r['bank'],account=r['account'],invoice=r['invoice'],
           amount_status=r['amount_status'],source_preview=r['source_preview'])
    if 'opening balance' in text:decision(x,'excluded','opening balance')
    elif 'reversal' in text and debit:decision(x,'excluded','reversal debit')
    elif re.search(r'\b(failed|declined|unsuccessful|reversed|cancelled|canceled|bounced|voided)\b',text):decision(x,'excluded','failed, cancelled or reversed payment')
    elif re.search(r'\b(not (?:yet )?(?:received|credited|paid)|awaiting payment|will (?:be |make |send |transfer |pay)|scheduled|promised|expected (?:by|on)|due tomorrow)\b',text):decision(x,'pending','payment not yet confirmed')
    elif re.search(r'\b(confirm (?:if|whether)|outstanding balance|payment request|please pay|reversal)\b',text):decision(x,'review','payment needs confirmation')
    elif 'returned' in text or 'crossed out' in text:decision(x,'excluded','returned or cancelled')
    elif debit:decision(x,'excluded','outgoing debit')
    elif re.search(r'own trf|own transfer|interest credit|neft return|salary transfer',text):decision(x,'excluded','non-collection')
    elif re.search(r'will come|future payment|scheduled to be|after release',text):decision(x,'pending','future payment')
    elif 'cheque register' in r['file'].lower() or r['cheque_bank']:decision(x,'pending','cheque clearance')
    elif r['previous_amount']:decision(x,'review','unmatched correction')
    elif 'approx' in text:decision(x,'review','approximate unidentified receipt')
    elif r['amount_status']=='hold_statement':decision(x,'review','statement mismatch')
    elif not value:decision(x,'review','missing or invalid amount')
    elif not x['date'] or not ref:decision(x,'review','missing date or reference')
    elif not x['builder']:decision(x,'review','unmapped payer')
    elif r['gross'] and (not all(money(r[k]) for k in ('gross','tax','net')) or Decimal(money(r['gross']))-Decimal(money(r['tax']))!=Decimal(value)):
        decision(x,'review','advice mismatch')
    elif r['gross'] and 'credited' not in text:decision(x,'pending','advice lacks credit confirmation')
    elif not (r['credit'] or r['direction'].upper() in ('C','CR','CREDIT') or 'credited' in text):decision(x,'review','unclear direction')
    else:decision(x,'candidate','matched credit')
    return x

def resolve(rows,names,bodies,registers):
    terms=index(names)
    out=[classify(r,terms) for r in rows]
    byid={x['id']:r for x,r in zip(out,rows)}
    groups=defaultdict(list)
    for x in out:
        if (x['source'],x['part']) in registers and x['status']!='excluded':decision(x,'pending','cheque clearance')
        if x['reference']:groups[x['currency'],x['reference']].append(x)
    # Short cheques require an independently repeated statement, never just a number.
    batches=defaultdict(list)
    for x in out:
        batches[x['source'],x['part'],x['page']].append(x)
    signatures={}
    for batch in batches.values():
        if len({v['reference'] for v in batch if len(v['reference'])>=8})<3:continue
        signature=[]
        for v in batch:
            context=tuple(sorted(norm(v[k]) for k in ('bank','account') if norm(v[k])))
            if not context or not v['amount'] or not v['date'] or not v['reference']:break
            signature.append((context,v['date'],v['amount'],v['currency'],v['reference'],
                              norm(byid[v['id']]['narration']),v['status']))
        if len(signature)==len(batch):
            sig=tuple(signature)
            for v in batch:signatures[v['id']]=sig
    for group in groups.values():
        for x in group:
            r=byid[x['id']]
            if r['previous_amount'] and x['amount'] and 'correction' in r['evidence'].lower():
                old=[y for y in group if y['status']=='candidate' and y['amount']==money(r['previous_amount']) and
                     (x['date']==y['date'] or datetime.fromisoformat(y['date']).strftime('%d/%m')==r['date'])]
                if len(old)==1 and all(v and v in bodies.get(x['source'],'') for v in (r['reference'],r['amount'],r['previous_amount'])):
                    y=old[0];y['amount']=x['amount'];y['amount_status']='corrected'
                    decision(y,'candidate','explicit email correction',x['id'])
                    decision(x,'excluded','correction notice',y['id'])
        for x in group:
            if x['reason']=='reversal debit':
                orig=[y for y in group if y['status']=='candidate' and y['amount']==x['amount'] and y['builder']==x['builder'] and y['bank']==x['bank'] and y['date']<=x['date']]
                if len(orig)==1:
                    decision(orig[0],'excluded','reversed credit',x['id'])
                    x['linked']=orig[0]['id']
        for x in group:
            if x['status']!='candidate' or not x['part'] or not re.search(r'revised statement|revised .{1,50}statement',bodies.get(x['source'],''),re.I):continue
            old=[y for y in group if y['source']!=x['source'] and y['status']=='candidate' and y['part'] and y['amount']!=x['amount']
                 and all(y[k]==x[k] for k in ('date','builder','bank')) and x['bank'] and norm(byid[y['id']]['narration'])==norm(byid[x['id']]['narration'])]
            if len(old)==1 and len(group)==2:
                decision(old[0],'superseded','revised statement',x['id'])
                decision(x,'candidate','replacement amount',old[0]['id'])
        seen={}
        for x in group:
            if x['status'] not in ('candidate','review') or not x['date'] or not x['amount']:continue
            raw=byid[x['id']]
            identity=x['builder'] or norm(raw['narration'])
            key=x['date'],x['amount'],identity
            y=seen.get(key)
            if not y:seen[key]=x;continue
            prior=byid[y['id']]
            revised=bool(re.search(r'revised .{0,50}statement',bodies.get(x['source'],''),re.I))
            if revised and x['source']!=y['source'] and x['bank'] and x['bank']==y['bank'] and x['builder'] and norm(raw['narration'])==norm(prior['narration']):
                decision(y,'duplicate','repeated in revision',x['id'])
                seen[key]=x
                continue
            same_statement=(x['source']!=y['source'] and x['id'] in signatures and
                            signatures[x['id']]==signatures.get(y['id']) and x['builder']==y['builder'])
            if (len(x['reference'])<8 and not same_statement) or not identity or (raw['balance'] and prior['balance'] and money(raw['balance'])!=money(prior['balance'])) or (x['invoice'] and y['invoice'] and x['invoice']!=y['invoice']):
                for v in [x,y]:decision(v,'review','reference collision')
            elif x['status']==y['status']:
                decision(x,'duplicate','repeat evidence',y['id'])
        active=[x for x in group if x['status']=='candidate']
        if len(active)>1 and len({x['date'] for x in active})==1:
            if len({x['builder'] for x in active})==1 and all(x['invoice'] and not byid[x['id']]['balance'] for x in active) and len({x['invoice'] for x in active})==len(active) and len({(x['source'],x['part']) for x in active})==1:
                root=active[0]
                root['amount']=str(sum(Decimal(x['amount']) for x in active))
                root['invoice']=' | '.join(x['invoice'] for x in active)
                root['amount_status']='allocated'
                decision(root,'candidate','combined invoice allocations')
                for x in active[1:]:decision(x,'allocation','included in combined payment',root['id'])
            elif not all(byid[x['id']]['balance'] for x in active):
                for x in active:decision(x,'review','reference collision')
    return out

def reviewed_payers(rows,names,notes):
    # No global fuzzy aliases. A visual correction is valid for one exact observation only.
    aliases=defaultdict(set)
    for n in names:
        for alias in n['bank_names']:aliases[norm(alias)].add(n['builder'])
    accepted={}
    for i,r in enumerate(rows):
        if not r['part'] or not r['credit'] or r['debit']:continue
        matching=[n for n in notes if all(r[k]==n[k] for k in ('source_preview','page','row','reference','currency'))
                  and date(r['date'])==n['date'] and money(r['credit'])==n['amount'] and r['payer']==n['original_payer']]
        if len(matching)!=1:continue
        n=matching[0]
        if len(aliases[norm(n['printed_payer'])])!=1:continue
        rows[i]=dict(r,payer=n['printed_payer'])
        accepted[i]=n
    return accepted

def triage(out,rows,docs):
    cases=defaultdict(list)
    for x,r in zip(out,rows):
        if x['status']!='review':continue
        if x['reason']=='unmapped payer':
            text=r['narration'].upper().strip()
            if re.match(r'UPI(?:[ /-]|$)',text) and not r['invoice']:
                decision(x,'review','UPI payer not linked to a builder')
            elif re.match(r'CASH DEPOSIT\b',text) and not r['payer'] and not r['invoice']:
                decision(x,'review','Cash deposit missing payer name')
            org=re.fullmatch(r'NEFT-[A-Z0-9]+-([A-Z ]+(?:LLP|LTD|LIMITED))',text)
            if org and (not r['payer'] or norm(r['payer'])==norm(org[1])):
                cases['Confirm builder mapping for '+org[1]].append(x)
                continue
        if x['reason']=='statement mismatch':
            cases['Reconcile statement '+x['file']].append(x)
        elif x['reason']=='approximate unidentified receipt':
            cases['Request exact amount, payer and reference for '+x['date']].append(x)
        elif x['reason']=='missing or invalid amount':
            cases['Request original amount for '+x['reference']].append(x)
        else:cases[x['reason']+' '+x['id']].append(x)
    result=[]
    for reason,group in cases.items():
        details=dict(action=reason,rows=[x['id'] for x in group],references=[x['reference'] for x in group if x['reference']])
        if all(x['amount'] and x['reason'] in ('unmapped payer','statement mismatch') for x in group) and len({x['currency'] for x in group})==1:
            details.update(currency=group[0]['currency'],observed_total=str(sum(Decimal(x['amount']) for x in group)))
        result.append(details)
    for doc in docs:
        if doc['status']=='request_clear_copy':
            result.append(dict(action='Request readable original for '+doc['file'],source=doc['source'],rows=[],references=[]))
    return result

def run(folder,quiet=False,check_unknown=False):
    folder=Path(folder)
    read=lambda n:json.loads((folder/n).read_text())
    rows=read('effective_rows.json');names=read('native_aliases.json')
    bodies={};registers=set();tasks=[];docs=[]
    for path in sorted((p for p in folder.glob('*.json') if p.stem.isdigit()),key=lambda p:int(p.stem)):
        report=read(path.name)
        source=report['name']
        docs.extend(report['statement_checks'])
        for p in report['pages']:
            meta=p['meta'];res=p.get('result')
            if not res:
                docs.append(dict(source=source,**meta,status='failed',error=p.get('error')))
                continue
            if not meta['page']:
                bodies[source]=(folder.parent.parent/'previews'/(p['sha256']+'.txt')).read_text()
            if 'cheque' in res['kind'].lower():registers.add((source,meta['part']))
            if meta['page'] and (any(not x['evidence'] or x['issue'] for x in res['rows']) or any(f['digest']==p['sha256'] for f in report['statement_checks'])):
                tasks.append(dict(source=source,report=path.name,digest=p['sha256'],**meta))
    first=resolve(rows,names,bodies,registers)
    from difflib import get_close_matches
    terms=index(names)
    for x,r in zip(first,rows):
        if x['reason']=='unmapped payer' and x['part'] and (check_unknown or any(get_close_matches(w,terms,n=1,cutoff=.90) for w in norm(r['payer']+' '+r['narration']).split() if len(w)>=6)):
            if not any((t['source'],t['part'],t['page'])==(x['source'],x['part'],x['page']) for t in tasks):
                path=next(f for f in folder.glob('*.json') if f.stem.isdigit() and read(f.name)['name']==x['source'])
                tasks.append(dict(source=x['source'],report=path.name,digest=Path(x['source_preview']).stem,part=x['part'],page=x['page'],file=x['file']))
    verified=read('verification.json') if (folder/'verification.json').exists() else []
    for t in verified:
        for fix in t['fixes']:
            from verify import supported_fix
            if not supported_fix(folder,t,fix,names):
                t['issues'].append(dict(row=fix.get('row',0),reason='Unconfirmed payer correction'))
                continue
            for r in rows:
                if (r['source'],r['part'],r['page'],r['row'],Path(r['source_preview']).stem)==(t['source'],t['part'],t['page'],fix['row'],t['digest']):
                    r['payer']=fix['builder']
    note_path=folder.parent.parent/'source_reviews.json'
    accepted=reviewed_payers(rows,names,json.loads(note_path.read_text()) if note_path.exists() else [])
    out=resolve(rows,names,bodies,registers)
    for i,note in accepted.items():
        if out[i]['status']=='candidate':out[i]['reason']='source-confirmed payer'
    save(folder/'applied_reviews.json',[dict(id=out[i]['id'],**n) for i,n in accepted.items()])
    for t in verified:
        for issue in t['issues']:
            docs.append(dict(source=t['source'],file=t['file'],page=t['page'],status='verification_issue',**issue))
            for x in out:
                if (x['source'],x['part'],x['page'])==(t['source'],t['part'],t['page']) and issue['row'] in (0,x['row']):
                    target=x['linked'] if x['status'] in ('duplicate','allocation') else x['id']
                    for y in out:
                        if y['id']==target and y['status']=='candidate':decision(y,'review','verification retry needed' if t.get('status')=='retry' else 'verification conflict')
    cases=triage(out,rows,docs)
    save(folder/'review_cases.json',cases)
    save(folder/'verification_queue.json',tasks)
    save(folder/'decisions.json',out)
    save(folder/'exceptions.json',dict(documents=[f for f in docs if f['status']!='derived'],rows=[x for x in out if x['status']=='review']))
    for file,data in [('decisions.csv',out),('receipt_candidates.csv',[x for x in out if x['status']=='candidate'])]:
        with (folder/file).open('w',encoding='utf-8-sig',newline='') as f:
            if out:
                w=csv.DictWriter(f,fieldnames=list(out[0]))
                w.writeheader()
                for x in data:w.writerow({k:"'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) else v for k,v in x.items()})
    summary=dict(counts=dict(Counter(x['status'] for x in out)),reasons=dict(Counter(x['reason'] for x in out)),verification_pages=len(tasks))
    save(folder/'decision_summary.json',summary)
    if not quiet:print(summary)
    return out
if __name__=='__main__':run(Path(sys.argv[1]))

