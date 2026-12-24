"""Evidence checks for the desk. Never mutate the original extraction or second reading."""
import json
from decimal import Decimal
from pathlib import Path
from reader import sha,validate,preview_suffix,signed_balance
from reconcile import inspect_statement
from intelligence import norm,date,money,identify,index
from verify import compare,verification_request

def consistent(first,second,names):
    """Allow a visible row to undergo normal checks despite a specific footer gap."""
    a,b=first['rows'],second['rows']
    if not a or first['warnings'] or second['warnings'] or first['controls']!=second['controls']:return False
    if compare(a,b,names)!=([],[]):return False
    terms=index(names)
    refs=set()
    for r,s in zip(a,b):
        if any(not r[k] or r[k]!=s[k] for k in ('bank','currency','account','reference')):return False
        if r['issue'] or s['issue'] or not date(r['date']) or r['reference'] in refs:return False
        refs.add(r['reference'])
        if signed_balance(r['balance'])!=signed_balance(s['balance']):return False
        if not money(r['debit'] or r['credit']):return False
        if r['credit'] and (not identify(r,terms) or not r['payer'] or norm(r['payer'])!=norm(s['payer'])):return False
    findings=[inspect_statement(t) for t in (first,second)]
    if not all(f and f.get('differences') for f in findings):return False
    x,y=findings
    if x['differences']!=y['differences'] or x['visible_end']!=y['visible_end']:return False
    gaps={k:Decimal(v) for k,v in x['differences'].items()}
    if gaps['debit_count'] or gaps['debit_total'] or gaps['credit_count']!=1 or gaps['credit_total']<=0:return False
    closes=[Decimal(f['printed_end']) for f in findings if f['printed_end']]
    return bool(closes) and all(c-Decimal(x['visible_end'])==gaps['credit_total'] for c in closes)

def eligible_pages(root,report,checks,names):
    for p in report['pages']:
        meta=p['meta']
        if not meta['page'] or sum(q['meta']['part']==meta['part'] for q in report['pages'])!=1:continue
        if not any(f['digest']==p['sha256'] and f['status']=='hold_statement' for f in report['statement_checks']):continue
        tasks=[t for t in checks if t['digest']==p['sha256'] and t['part']==meta['part'] and t['page']==meta['page']]
        if len(tasks)!=1 or tasks[0].get('status')!='compared' or tasks[0]['issues']:continue
        try:
            blob=(root/'previews'/(p['sha256']+preview_suffix(p['format']))).read_bytes()
            if sha(blob)!=p['sha256']:continue
            _,name=verification_request(meta,blob)
            if name!=tasks[0]['cache']:continue
            second=validate(json.loads((root/'verification_cache'/name).read_text()))
            raw=[r for r in report['effective_rows'] if r['part']==meta['part']]
            if len(raw)!=len(p['result']['rows']) or any(any(r[k]!=v for k,v in original.items()) for r,original in zip(raw,p['result']['rows'])):continue
            if consistent(p['result'],second,names):yield meta['part']
        except (OSError,ValueError,KeyError,TypeError,ArithmeticError,RuntimeError):
            continue

def investigate(rows,bodies):
    """Re-evaluate against all sources after every import or reviewer decision."""
    verified=[y for y in rows if y['status']=='verified']
    for x in rows:
        if x['status']!='review':continue
        if x['reason']=='UPI payer not linked to a builder':
            x['investigation']='Check the payment reference against the builder’s payment advice.'
        elif x['reason']=='Cash deposit missing payer name':
            x['investigation']='Check the deposit slip for the payer’s name.'
        elif x['reason']=='unmapped payer' and norm(x['payer']):
            payer=norm(x['payer'])
            related=[y for y in rows if norm(y['payer'])==payer and y['reason']=='unmapped payer']
            mentions=sum(payer in body for body in bodies)
            known={y['builder'] for y in verified if norm(y['payer'])==payer}
            x['investigation']=f'{len(related)} unmapped receipts · {mentions} email bodies mention this name. '
            x['investigation']+=('Prior builder match: '+next(iter(known))+'. Confirm the alias before reuse.' if len(known)==1 else 'No unique verified builder. Confirm the bank name once in Builder directory.')
        elif x['reason']=='missing or invalid amount' and x['reference']:
            peers=[y for y in rows if y['id']!=x['id'] and y['reference']==x['reference']]
            x['investigation']=f'{len(peers)} other records with this reference. Request the exact amount or matching credit.'
            if len(peers)!=1:continue
            y=peers[0]
            if (y['status']=='verified' and y['source']!=x['source'] and y['part'] and not x['part']
                and len(x['reference'])>=10 and x['reference'].isalnum() and not x['amount']
                and all(x[k] and x[k]==y[k] for k in ('date','currency','builder','bank','account'))
                and not x['assumed_currency'] and not y['assumed_currency']
                and (not x['invoice'] or x['invoice']==y['invoice'])):
                x.update(status='duplicate',reason='Masked amount confirmed by statement',linked=y['id'],
                         investigation=f"Already counted in {y['label']} · {y['currency']} {y['amount']}")
        elif x['reason']=='approximate unidentified receipt' and x['amount']:
            bank=norm(x['bank']).split()
            candidates=[y for y in verified if y['part'] and y['date']==x['date'] and y['currency']==x['currency']
                        and bank and bank[0] in norm(y['bank']).split()
                        and abs(Decimal(y['amount'])-Decimal(x['amount']))<=Decimal(x['amount'])*Decimal('.10')]
            x['investigation']=f'{len(candidates)} possible statement credits within 10% on this date with a matching bank name. '+', '.join(f"{y['builder']} {y['currency']} {y['amount']} ({y['reference']})" for y in candidates[:4])+' Seek an exact reference before linking.'
