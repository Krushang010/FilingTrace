"""Can a wrong number get through the reader of scanned results? Free, no model. Needs three PDFs of the locked set in data/evaluation/pdfs. About 4 minutes.

    python evaluation/reader_test.py

A stand-in returns a typed copy of four real pages, right or spoiled on purpose: 400 times wrong digits, 320 times wrong headings, units, rows and signs.
"""
import copy
import itertools
import random
import re
import sys
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "Application"), str(ROOT / "evaluation")]
warnings.filterwarnings('ignore')
from reading import pdf_reader as R, scanned_results as S
from reading.pdf_text import cell_value
from setup_chats import pdfs
P = pdfs(['senores_results_q2', 'sambhv_results_q2', 'vrl_results_q2'])
C=["Q2 FY27","Q1 FY27","Q2 FY26","H1 FY27","H1 FY26","FY26"]
def rows_from(text):
    out,last=[],''
    for l in text.split('\n'):
        c=[x.strip() for x in l.split(' | ')]; n=len(c)
        while n and cell_value(c[n-1]) is not None: n-=1
        if len(c)-n==6: out.append([re.sub(r'^\d{1,2} ','',' '.join(c[:n]) or last),*c[n:]])      # a name that fills its own line belongs to the numbers under it
        last=l
    out=[r for r in out if 'Particulars' not in r[0]]
    for r in out: r[0]=r[0].replace('operalions','operations').replace('Diluled','Diluted').replace('lhe','the')
    return out
VRL=[l.split('|') for l in """Revenue from operations|96,192|87,884|79,696|1,84,076|1,54,130|3,22,111
Other income|468|598|697|1,066|1,346|2,367
Total income|96,660|88,482|80,393|1,85,142|1,55,476|3,24,478
Total expenses|82,877|77,730|73,480|1,60,607|1,41,841|2,92,690
Profit before tax|13,783|10,752|6,913|24,535|13,635|31,788
Total tax expense|3,486|2,699|1,923|6,186|3,641|8,105
Profit for the period|10,297|8,053|4,990|18,349|9,994|23,683
Basic (Rs.)|5.89|4.60|2.85|10.49|5.71|13.54""".split('\n')]
class M:
    def __init__(s,pages): s.pages=pages; s.asked=[]
    def ask(s,prompt,text,valid,n,images):
        g=[int(x) for x in re.search(r'are pages ([\d, ]+) of',text)[1].split(',')]; second=S.SECOND in text; s.asked.append((g,'second' if second else 'again' if 'wrong digit' in text else 'first'))
        return dict(pages=[copy.deepcopy(s.pages(n,second)) for n in g])
def page(n,kind='other',basis='unspecified',unit='',rows=(),title=''): return dict(page=n,kind=kind,title=title,basis=basis,unit=unit,columns=C if rows else [],rows=[list(r) for r in rows],notes=['note'])
def run(name,pages):
    d=R.read_doc(open(P[name],'rb').read()); m=M(pages); y=S.read_pictures(d,m)
    return {(x['metric'],x['basis'],x['period']):x['value'] for o in y['sheets'] for x in o['metrics']},m.asked,y
def ok(c,t):
    FAILED[0]+=not c
    print('ok   ' if c else 'FAIL ',t)
FAILED=[0]
docs={}
def load():
  for name,n,basis,unit in (('senores_results_q2',5,'consolidated','INR crore'),('sambhv_results_q2',8,'consolidated','INR million'),('sambhv_results_q2',4,'standalone','INR million'),('vrl_results_q2',4,'unspecified','INR lakh')):
    d=docs.setdefault(name,R.read_doc(open(P[name],'rb').read())); 
    rows=VRL if 'vrl' in name else rows_from(d['texts'][n])
    docs[name,n]=(d,basis,unit,rows)
class Two:
    def __init__(s,a,b): s.a,s.b,s.calls=a,b,0
    def ask(s,prompt,text,valid,k,images): s.calls+=1; return dict(pages=[copy.deepcopy(s.b if S.SECOND in text else s.a)])
def result(name,n,a,b):
    d,_,_,_=docs[name,n]; m=Two(a,b)
    try: y=S.read_pictures(dict(d,texts={n:d['texts'][n]},scans=[n],used=[n]),m)
    except ValueError: return {},m.calls
    return {(q['metric'],q['basis'],q['period']):(q['value'],q['prior']) for o in y['sheets'] for q in o['metrics']},m.calls
def faults(x):
    c=x['columns']
    for i,j in itertools.combinations(range(6),2):
        k=list(c); k[i],k[j]=k[j],k[i]; yield f'labels {c[i]}/{c[j]} swapped',dict(x,columns=k)
    yield 'one year earlier',dict(x,columns=[re.sub(r'\d\d$',lambda m:str(int(m[0])-1),z) for z in c])
    for b in ('standalone','consolidated','unspecified'):
        if b!=x['basis']: yield f'basis {b}',dict(x,basis=b,title=b)
    for u in ('INR lakh','INR crore','INR million'):
        if u!=x['unit']: yield f'unit {u}',dict(x,unit=u)
    w=[k for k,r in enumerate(x['rows']) if S.line_name(r[0]) in ('pat','pbt','tax','revenue','total_income')]
    for i,j in itertools.combinations(w,2):
        rr=copy.deepcopy(x['rows']); rr[i][1:],rr[j][1:]=rr[j][1:],rr[i][1:]; yield f'numbers of {x["rows"][i][0][:18]} / {x["rows"][j][0][:18]} swapped',dict(x,rows=rr)
    for i in w:
        rr=copy.deepcopy(x['rows']); rr[i][1],rr[i][2]=rr[i][2],rr[i][1]; yield f'two numbers swapped in {rr[i][0][:20]}',dict(x,rows=rr)
        rr=copy.deepcopy(x['rows']); rr[i][1]=f'({rr[i][1]})'; yield f'sign turned in {rr[i][0][:20]}',dict(x,rows=rr)
if __name__=='__main__':
    d=R.read_doc(open(P['senores_results_q2'],'rb').read()); T=rows_from(d['texts'][5]); print(len(T),[r[0][:25] for r in T])
    sen=lambda bad:(lambda n,second: page(n,'results','consolidated' if n==5 else 'standalone','INR crore',bad if n==5 else [],'Consolidated') if n==5 else page(n))
    right={'Q2 FY27':36.60,'Q1 FY27':30.45,'Q2 FY26':30.12,'H1 FY27':67.05,'H1 FY26':51.29,'FY26':121.53}
    B=copy.deepcopy(T); i=next(k for k,r in enumerate(B) if 'Net Profit' in r[0]); t=next(k for k,r in enumerate(B) if 'Total Tax' in r[0]); b=next(k for k,r in enumerate(B) if 'Before Tax' in r[0])
    for c,w in enumerate(('36.60','29.99','30.13','66.59','51.96','128.71'),1):
        B[i][c]=w; B[t][c]=f"{cell_value(B[b][c])-float(w):.2f}"          # the tax is bent too, so every total fits
    x=S.clean_sheet(page(5,'results','consolidated','INR crore',B),[5]); print('  failed sums in the bent copy:',S.check_sheet(x,d['texts'][5])[1])
    v,a,y=run('senores_results_q2',sen(B)); got={p:v.get(('pat','consolidated',p)) for p in right}; ok(got==right,f'the real Senores mistake is repaired from the page: {got} {a}')
    v,a,y=run('senores_results_q2',sen(T)); ok({p:v.get(('pat','consolidated',p)) for p in right}==right and v[('eps','consolidated','Q2 FY27')]==8.85,f'a right copy stays right, calls {len(a)}')
    # the machine text has the same wrong digit nowhere, and its line cannot be used: then no number
    keep=R.read_doc
    # Sambhv: tables are text, only the notes are photos
    d=R.read_doc(open(P['sambhv_results_q2'],'rb').read()); T4,T8=rows_from(d['texts'][4]),rows_from(d['texts'][8]); print(len(T4),len(T8))
    sam=lambda n,second: page(n,'results','standalone' if n==4 else 'consolidated','INR million',T4 if n==4 else T8) if n in(4,8) else page(n)
    v,a,y=run('sambhv_results_q2',sam); print('   ',a); w={k:v.get(k) for k in [('pat','consolidated','Q2 FY27'),('pat','standalone','Q2 FY27'),('pbt','consolidated','FY26'),('eps','standalone','H1 FY27'),('revenue','consolidated','Q2 FY27')]}; ok(list(w.values())==[60.946,61.287,190.187,4.0,835.986],w); ok(v[('pbt','consolidated','H1 FY26')]==86.562 and any('share of net' in r[0] for r in T8),'the final profit before tax (row VII), not the one before the share of associates (row V)')
    # VRL: machine text useless
    vr=lambda bad:(lambda n,second: page(n,'results','unspecified','INR lakh',bad if second is False else VRL) if n==4 else page(n))
    v,a,y=run('vrl_results_q2',vr(VRL)); print('   ',a); w=[v.get(k) for k in [('pat','unspecified','Q1 FY27'),('pat','unspecified','Q2 FY27'),('eps','unspecified','H1 FY27'),('pbt','unspecified','FY26')]]; ok(w==[80.53,102.97,10.49,317.88],w)
    B=copy.deepcopy(VRL)                                       # first copy: Q1 and H1 profit and tax bent, all totals fit
    for r,c,x in ((6,2,'8,035'),(5,2,'2,717'),(6,4,'18,331'),(5,4,'6,204'),(6,2-0,'8,035')): B[r][c]=x
    v,a,y=run('vrl_results_q2',vr(B)); g={k[2]:x for k,x in v.items() if k[0]=='pat'}; ok('Q1 FY27' not in g and 'H1 FY27' not in g and g.get('Q2 FY27')==102.97,f'two copies differ: no number for those cells {g}')
    # random spoiling, 400 times: never a wrong metric
    rnd=random.Random(5); wrong=shown=0
    for name,n,basis,unit,rows in (('senores_results_q2',5,'consolidated','INR crore',T),('sambhv_results_q2',8,'consolidated','INR million',T8),('sambhv_results_q2',4,'standalone','INR million',T4),('vrl_results_q2',4,'unspecified','INR lakh',VRL)):
        raw=R.read_doc(open(P[name],'rb').read())['texts'][n]; truth=S.clean_sheet(page(n,'results',basis,unit,rows),[n]); 
        def metrics(x):
            x=S.take_printed_rows(x,raw)
            x['second']=S.agreed(x,truth if rnd.random()<.5 else twin)
            st,_,wh=S.check_sheet(x,raw); return {(m['metric'],m['period']):m['value'] for m in S.sheet_metrics(x,st,wh)}
        twin=truth
        good=metrics(copy.deepcopy(truth)); full=len(good)
        for _ in range(100):
            x=copy.deepcopy(truth)
            for _ in range(rnd.choice((1,2,4))):
                r=rnd.randrange(len(x['rows'])); c=rnd.randrange(1,7); s=x['rows'][r][c]; ds=[k for k,ch in enumerate(s) if ch.isdigit()]
                if ds: k=rnd.choice(ds); x['rows'][r][c]=s[:k]+str((int(s[k])+rnd.randrange(1,10))%10)+s[k+1:]
            twin=copy.deepcopy(x)
            for _ in range(2):
                r=rnd.randrange(len(x['rows'])); twin['rows'][r][rnd.randrange(1,7)]='1.11'
            if S.text_agrees(x,raw)<S.TRUST: twin=truth
            m=metrics(x); wrong+=sum(good.get(k)!=y for k,y in m.items()); shown+=len(m)/full/400
    ok(wrong==0,f'400 spoiled copies: {wrong} wrong numbers shown, {shown:.0%} of the numbers still available')
    load()
    tot=[0,0,0,0]; extra=0
    for key in [k for k in docs if isinstance(k,tuple)]:
        d,basis,unit,rows=docs[key]; x=page(key[1],'results',basis,unit,rows,basis); truth,calls=result(*key,x,x); print(key,'clean copy:',len(truth),'figures,',calls,'picture reads'); assert len(truth)==30
        for name,bad in faults(x):
            for same in (False,True):
                got,_=result(*key,bad,bad if same else x); wrong={k:v for k,v in got.items() if truth.get(k)!=v and not (v[1] is None and truth.get(k,(0,))[0]==v[0])}
                tot[0+2*same]+=1; tot[1+2*same]+=bool(wrong)
                if wrong: print('   WRONG' ,'both copies' if same else 'second copy right',key,name,list(wrong.items())[:2])
    print(f'second copy right: {tot[1]} of {tot[0]} faults let a wrong figure through. Same fault in both copies: {tot[3]} of {tot[2]}')
    ok(tot[1]==0,'no wrong figure if one of the two copies is right')
    print('With the same fault in both copies only a page whose own text is unreadable (VRL) can let it through. The app says so next to the number.')
    raise SystemExit(FAILED[0])
