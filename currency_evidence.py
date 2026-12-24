"""Conservative currency linkage. Never infer currency from a payer or number format."""
import re
from collections import defaultdict
from reader import number,signed_balance
from reconcile import controls
from intelligence import norm

def statement_code(pages):
    rows=[]
    totals=[]
    headers=[]
    for p in pages:
        r=p['result']
        if not r['rows']:
            if r['kind']=='terms_and_conditions' or 'blank' in str(r['warnings']).lower():continue
            return
        if r['kind']!='bank_statement' or r['warnings']:return
        headers.append(r['context'])
        rows.extend(r['rows'])
        totals.extend(r['controls'])
    if not rows or len(totals)!=1:return
    codes=re.findall(r'\bcurrency\s*:?\s*([A-Z]{3})\b',' '.join(headers),re.I)
    if not codes or len(set(codes))!=1 or not re.search(r'\bcurrency\s*:?\s*'+codes[0]+r'\b',headers[0],re.I):return
    code=codes[0].upper()
    if rows[0]['currency']!=code or not rows[0]['account'] or not rows[0]['bank']:return
    if len({r['bank'] for r in rows})!=1:return
    for key in ('account','currency'):
        if any(r[key] and r[key]!=rows[0][key] for r in rows+totals):return
    opening=re.findall(r'opening balance\s*:?\s*([0-9,.]*[0-9](?:[ \t]*(?:Dr|Cr)\b)?)',' '.join(headers),re.I)
    if len(opening)!=1:return
    prev=signed_balance(opening[0])
    for row in rows:
        if row['issue'] or bool(row['credit'])==bool(row['debit']):return
        prev+=number(row['credit'] or '0')-number(row['debit'] or '0')
        if signed_balance(row['balance'])!=prev:return
    if any(number(totals[0][k])!=v for k,v in controls(rows).items()):return
    for closing in re.findall(r'closing balance\s*:?\s*([0-9,.]*[0-9](?:[ \t]*(?:Dr|Cr)\b)?)',' '.join(headers),re.I):
        if signed_balance(closing)!=prev:return
    return code

def statements(report):
    parts=defaultdict(list)
    for p in report['pages']:
        if p['meta']['page']:parts[p['meta']['part']].append(p)
    found={}
    for part,pages in parts.items():
        try:
            if [p['meta']['page'] for p in pages]!=list(range(1,len(pages)+1)):continue
            code=statement_code(pages)
            if code:found[part]=code
        except (KeyError,ValueError,TypeError,ArithmeticError):continue
    return found

def linked_codes(out,raw,backed,blocked):
    groups=defaultdict(list)
    for x in out:groups[x['reference']].append(x)
    for pair in groups.values():
        if len(pair)!=2:continue
        a,b=sorted(pair,key=lambda x:x['page'])
        if a['page'] or not b['page'] or a['status']!='candidate' or not a['assumed_currency']:continue
        if b['status']!='duplicate' or b['reason']!='repeat evidence' or b['linked']!=a['id']:continue
        if b['id'] in blocked or a['id'] in blocked or b['assumed_currency']:continue
        if not re.fullmatch('[A-Z0-9]{10,}',a['reference']):continue
        if any(not a[k] or a[k]!=b[k] for k in ('builder','amount','date','currency')):continue
        if backed.get((b['source'],b['part']))!=b['currency']:continue
        if any(raw[x['id']]['issue'] or raw[x['id']]['debit'] for x in pair):continue
        if not raw[b['id']]['credit'] or b['amount_status']!='as_read':continue
        if a['bank'] and norm(a['bank']).split()[:1]!=norm(b['bank']).split()[:1]:continue
        if a['account'] and a['account']!=b['account']:continue
        a.update(assumed_currency=False,currency_source=f"Matching statement · {b['file']} p{b['page']} row {b['row']}")

def allow_sample(x,approved):
    if (x['status']=='verified' and x['currency']=='INR' and x['assumed_currency']
        and x.get('version') and approved.get(x['id'])==x['version']):
        x.update(sample_inr=True,currency_source='Assumed INR · fictional sample only')
