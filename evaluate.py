"""Standalone evaluation. No Supabase writes or access to actual inboxes."""
from tempfile import TemporaryDirectory
from pathlib import Path
from desk import Desk,write_record
from time import monotonic
from io import BytesIO
from PIL import Image,ImageDraw,ImageFont
import os,json,collections
MASTER=[dict(builder='Juniper Homes',bank_names=['Orion Crest Estates LLP','Orion Crest','OC Estates'])]
def fixture(i):
    ref=f'JV202611{i:04}'
    amount=f'{1210+i*17}.25'
    payer='Orion Crest Estates LLP'
    currency='INR'
    status='Received'
    outcome='verified'
    if i<=15:group='Plain text'
    elif i<=25:group='HTML table'
    elif i<=40:group='PDF'
    elif i<=50:group='Scan'
    elif i<=60:
        group='Builder variants'
        payer=['ORION CREST','OC Estates','Juniper Homes','Orion-Crest','Orion Crest Estates L.L.P.'][i%5]
    elif i<=70:group='Forwarded duplicate';outcome='duplicate'
    elif i<=80:
        group='Nonpayments'
        status,outcome=[('Failed','excluded'),('Scheduled','pending'),('Reversed','excluded'),('Declined','excluded'),('Not received','pending')][i%5]
    elif i<=90:
        group='Ambiguous';outcome='review'
        if i%2:payer='Horizon Consulting'
    elif i<=95:
        group='Currencies';currency=['AED','USD','EUR','AUD','SGD'][i%5]
    else:group='Conflicting payer';payer='Orion Crest and Indigo Towers';outcome='review'
    date='17/11/2026' if not (81<=i<=90 and i%2==0) else 'not available'
    fields=[f'Payer: {payer}',f'Date: {date}',f'Currency: {currency}',f'Amount: {amount}',f'Reference: {ref}','Direction: CR',f'Status: {status}']
    if group in ('PDF','Scan'):
        im=Image.new('RGB',(1250,960),'white')
        draw=ImageDraw.Draw(im)
        font=ImageFont.truetype('DejaVuSans.ttf',34)
        draw.text((40,40),'Payment advice | Fictional Bank',fill='black',font=font)
        for j,line in enumerate(fields[i%6:]+fields[:i%6]):draw.text((60+(i%3)*60,150+j*95),line,fill='black',font=font)
        f=BytesIO()
        if group=='Scan':im.rotate(i%5-2,fillcolor='white').save(f,'JPEG',quality=55)
        else:im.save(f,'PDF',resolution=130)
        name='advice.pdf' if group=='PDF' else 'scan.jpg'
        raw=f.getvalue()
    else:
        name='advice.eml'
        plain='\n'.join(fields[i%6:]+fields[:i%6])
        raw=('Subject: Transfer advice\nContent-Type: text/plain\n\n'+plain).encode()
        if group=='HTML table':
            raw=f"""Subject: Bank summary
Content-Type: text/html

<table><tr><th>Date</th><th>Description</th><th>Chq / Ref No</th><th>Amount</th><th>Dr / Cr</th><th>Currency</th></tr>
<tr><td>{date}</td><td>NEFT INWARD {ref} {payer}</td><td>{ref}</td><td>{amount}</td><td>CR</td><td>{currency}</td></tr></table>""".encode()
    return group,name,raw,outcome,ref,amount,currency

def evaluate(key=None,only_images=False):
    cases=[fixture(i) for i in range(1,101)]
    results=[]
    for i,(group,name,raw,expected,ref,amount,currency) in enumerate(cases,1):
        image=group in ('PDF','Scan')
        if only_images and not image:continue
        start=monotonic()
        actual='unavailable';correct=False
        try:
            with TemporaryDirectory() as tmp:
                d=Desk(tmp)
                with d.db() as db:write_record(db,'master',MASTER+[dict(builder='Indigo Towers',bank_names=[])])
                if expected=='duplicate':
                    d.ingest(name,raw,key)
                    raw=raw.replace(b'Transfer advice',b'Forwarded transfer advice')
                d.ingest(name,raw,key)
                rows=d.snapshot()['rows']
                if rows:
                    row=rows[-1];actual=row['status']
                    correct=actual==expected and len(rows)==(2 if expected=='duplicate' else 1)
                    if expected=='verified':
                        correct=correct and (row['reference'],row['date'],row['amount'],row['currency'],row['builder'])==(ref,'2026-11-17',amount,currency,'Juniper Homes')
        except Exception as exc:
            if key:actual=type(exc).__name__
        results.append(dict(case=i,group=group,expected=expected,actual=actual,passed=correct,ms=round((monotonic()-start)*1000)))
        if only_images:print("Synthetic metric",json.dumps(results[-1]),flush=True)
    return results
if __name__=='__main__':
    rows=evaluate(os.getenv('EVALUATION_GEMINI_KEY'))
    print(json.dumps(rows,indent=2))

def run_once():
    from cloud import connect
    if os.getenv('RUN_FIXTURES')!='sample-v1':return
    with connect(os.environ['SUPABASE_DB_PASSWORD']) as db:
        if not db.execute("insert into showcase.settings(id,data) values ('evaluation:sample-v1','true') on conflict do nothing returning id").fetchone():return
    evaluate(os.environ['GEMINI_API_KEY'],True)
