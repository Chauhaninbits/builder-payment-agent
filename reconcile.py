"""Offline, evidence-linked statement checks. Input reports remain immutable."""
from pathlib import Path
import json,re,sys
from decimal import Decimal
from reader import number,signed_balance,posting,save,check,preview_suffix

def controls(rows):
    return {side+'_'+what:value for side in ('debit','credit')
            for values in [[number(r[side]) for r in rows if r[side]]]
            for what,value in [('count',len(values)),('total',sum(values,Decimal(0)))]}

def inspect_statement(result):
    rows=[posting(x).copy() for x in result['rows']]
    if len(result['controls'])!=1 or len({(x['account'],x['currency']) for x in rows})!=1:return
    c=result['controls'][0]
    if not all(c[k] for k in ('credit_count','debit_count','credit_total','debit_total')):return
    if (c['account'],c['currency'])!=(rows[0]['account'],rows[0]['currency']):return
    if not all(r['balance'] for r in rows) or any(r['credit'] and r['debit'] for r in rows):return
    op=re.search(r'Opening balance\s*:?\s*([\d,.]+(?:[ \t]*(?:Dr|Cr))?)',result['context'],re.I)
    if not op:return
    prev=signed_balance(op[1])
    missing=[];observed=controls(rows)
    for i,r in enumerate(rows):
        bal=signed_balance(r['balance'])
        delta=bal-prev
        prev=bal
        if not r['credit'] and not r['debit']:
            if r['amount'] or not r['reference'] or not delta:return
            missing.append((i,delta))
        elif number(r['credit'] or '0')-number(r['debit'] or '0')!=delta:return
    gaps={k:number(c[k])-v for k,v in observed.items()}
    close=re.search(r'Closing balance\s*:?\s*([\d,.]+(?:[ \t]*(?:Dr|Cr))?)',result['context'],re.I)
    if len(missing)==1:
        if re.search(r'closing balance',result['context'],re.I) and (not close or signed_balance(close[1])!=prev):
            return dict(status='hold_statement',basis='Closing balance is inconsistent or unreadable.')
        i,delta=missing[0]
        side='credit' if delta>0 else 'debit'
        target=rows[i]
        if target['direction'].strip().upper() not in ('',side.upper(),side[0].upper(),side[0].upper()+'R'):return
        if any(target[k] for k in ('gross','net','tax','previous_amount')):return
        if any(number(r[k])<0 for r in rows for k in ('credit','debit') if r[k]):return
        rows[i][side]=str(abs(delta))
        if any(v!=number(c[k]) for k,v in controls(rows).items()):return
        return dict(status='derived',row=i+1,reference=rows[i]['reference'],side=side,
                    previous_balance=str(signed_balance(rows[i-1]['balance']) if i else signed_balance(op[1])),
                    current_balance=str(signed_balance(rows[i]['balance'])),amount=str(abs(delta)),currency=c['currency'],balance_change=str(delta),
                    total_residual=str(gaps[side+'_total']),basis='All running balances, counts and totals agree after filling one blank.')
    if not missing and any(gaps.values()):
        return dict(status='hold_statement',currency=c['currency'],differences={k:str(v) for k,v in gaps.items()},
                    visible_end=str(prev),printed_end=str(signed_balance(close[1])) if close else None,
                    basis='Visible balances reconcile but summary differs. Do not create a transaction.')

def apply_checks(report):
    """Build an effective view for both web and CLI. Preserve API responses verbatim."""
    findings=[];effective=[];units=[]
    pages=report['pages']
    for p in pages:
        r=p.get('result')
        if not r:
            units.append(p)
            continue
        meta=p['meta']
        where=dict(source=report['name'],**meta,digest=p['sha256'])
        finding=None
        if not r['rows'] and re.search('unreadable|blurred',str(r['warnings']),re.I):
            finding=dict(status='request_clear_copy')
        if r['rows']:
            try:finding=inspect_statement(r)
            except ValueError:finding=None
        copied=[row.copy() for row in r['rows']]
        if finding and finding['status']=='derived':
            row=copied[finding['row']-1]
            same_part=sum(q['meta']['part']==meta['part'] for q in pages)
            if same_part!=1 or not all(row[k].strip() for k in ('account','currency','date','reference')):
                finding=dict(status='hold_statement',basis='Insufficient single-page account or row context.')
            else:
                row[finding['side']]=finding['amount']
        if finding:findings.append(dict(**where,**finding))
        units.append(dict(p,result=dict(r,rows=copied)))
        for j,row in enumerate(copied,1):
            status='as_read'
            if finding and finding['status']=='hold_statement':status='hold_statement'
            elif finding and finding.get('row')==j:status='derived'
            elif not any(row[k] for k in ('credit','debit','net','amount')) or re.search(r'#{2,}',row['amount']):
                status='unresolved'
            effective.append(dict(source=report['name'],**meta,row=j,
                source_preview=p['sha256']+preview_suffix(p['format']),amount_status=status,**row))
    report['statement_checks']=findings
    report['effective_rows']=effective
    report['raw_alerts']=report['alerts']
    report['alerts']=check(units)
    for f in findings:
        if f['status']=='hold_statement':
            report['alerts'].append([f['file'],f['basis']])
    return report

def audit(folder):
    findings=[]
    for path in sorted(folder.glob('???.json')):
        report=json.loads(path.read_text())
        findings.extend(apply_checks(report)['statement_checks'])
    save(folder/'statement_checks.json',findings)
    return findings
if __name__=='__main__':
    print(json.dumps(audit(Path(sys.argv[1])),indent=2))
