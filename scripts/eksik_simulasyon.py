"""Eksik oyuncu bilgisi (analiz_uclu.json haber notları) tahmini iyileştirir miydi? Kredi/AI harcamaz, dosya değiştirmez.
Kullanım (depo kökünden): python scripts/eksik_simulasyon.py. İlk ölçüm 26 Aralık 2026: 94 maç, kanıt yok."""
import json,re,glob,sys,math,random,unicodedata,difflib
sys.path.insert(0,'scripts')
import run_daily as r
f=lambda s:unicodedata.normalize('NFKD',s.replace('ı','i').replace('ø','o')).encode('ascii','ignore').decode().lower()
S={}
for x in glob.glob('data/predictions/*.json'):
    for p in json.load(open(x)):S[p['mac_id']]=p
R=r.load_final_scores();d=json.load(open('data/analiz_uclu.json'))
def count(t,team,other):
    sec=re.split(r'\n[^\n]{0,8}(?:2\)|\**\s*Muhtemel)',t,flags=re.I)[0]
    best=None
    for line in sec.split('\n'):
        m=re.match(r'[\s*\-•]*([^:]{3,45}?)\**\s*:\**\s*(.+)',line)
        if not m or re.search('sakat|cezal',m[1],re.I):continue
        n=f(m[1]);s=lambda a:max(difflib.SequenceMatcher(None,n,f(a)).ratio(),.9 if any(w in f(a).split() for w in n.split() if len(w)>3) else 0)
        if s(team)>.55 and s(team)>=s(other):
            if re.search('bulunamad|yok\\b',m[2],re.I) and ',' not in m[2]:return 0
            # parantez içindeki virgüller isim değildir
            items=[i for i in re.split(r'[,;.]| ve ',re.sub(r'\(([^)]*)\)',lambda z:'~' if re.search('şüph|belirsiz',z[1],re.I) else '',m[2])) if re.search(r'[A-ZÇÖŞÜİ]',i)]
            best=sum(.5 if '~' in i else 1 for i in items)
    return best
rows=[];tot=0
for day,rec in d.items():
    for mid,t in (rec.get('arastirma')or{}).items():
        tot+=1;p=S.get(mid);q=R.get(mid)
        if not(p and q and t):continue
        h,a=count(t,p['ev_sahibi'],p['deplasman']),count(t,p['deplasman'],p['ev_sahibi'])
        if h is None or a is None:continue
        rows.append((p,q,h,a))
print('haber notu',tot,'| sonucu olan ve iki takımı da okunabilen',len(rows))
fav=[];
for p,q,h,a in rows:
    if p['tahmin']=='X':continue
    fa,oa=(h,a) if p['tahmin']=='1' else (a,h)
    fav.append((p['olasiliklar'][p['tahmin']],q['sonuc']==p['tahmin'],fa-oa))
def rep(n,l):
    if not l:return print(n,0)
    e=sum(x[0] for x in l)/len(l);g=sum(x[1] for x in l)/len(l);se=math.sqrt(sum(x[0]*(1-x[0]) for x in l))/len(l)
    print(f'{n}: {len(l)} maç, beklenen %{e*100:.0f}, gerçekleşen %{g*100:.0f}, fark {100*(g-e):+.0f} (±{196*se:.0f})')
rep('Tümü',fav);rep('Favorinin eksiği 2+ fazla',[x for x in fav if x[2]>=2]);rep('Fark az',[x for x in fav if -2<x[2]<2]);rep('Rakibin eksiği 2+ fazla',[x for x in fav if x[2]<=-2])
# maç dışı bırakmalı deneme: logit(p)+a  ve  logit(p)+a+b*fark
lg=lambda p:math.log(p/(1-p));sg=lambda z:1/(1+math.exp(-z))
def fit(T,use):
    a=b=0.
    for _ in range(300):
        ga=gb=0
        for p,y,k in T:
            e=y-sg(lg(p)+a+b*k/3);ga+=e;gb+=e*k/3
        a+=1.5*(ga-a)/len(T)
        if use:b+=1.0*(gb-b)/len(T)
    return a,b
def loo(use):
    L=0;hit=[]
    for i,(p,y,k) in enumerate(fav):
        a,b=fit(fav[:i]+fav[i+1:],use);z=sg(lg(p)+a+b*k/3);l=-math.log(z if y else 1-z);L+=l;hit.append(l)
    return L/len(fav),hit
base=[-math.log(p if y else 1-p) for p,y,k in fav]
A,ha=loo(False);B,hb=loo(True);print(f'hata puanı (düşük iyi): bugünkü {sum(base)/len(base):.4f} | yalnız genel düzeltme {A:.4f} | eksik oyuncu eklenince {B:.4f}');print('eksik oyuncu katsayısı',fit(fav,True))
random.seed(1);dl=[x-y for x,y in zip(ha,hb)];bs=sorted(sum(random.choices(dl,k=len(dl)))/len(dl) for _ in range(4000));print(f'kazanç {sum(dl)/len(dl):+.4f} %95 aralık {bs[100]:+.4f}..{bs[3900]:+.4f}')
# güçlü tahminlerde eleme kuralı olsaydı
st=[(p['olasiliklar'][p['tahmin']],q['sonuc']==p['tahmin'],((h-a) if p['tahmin']=='1' else (a-h))) for p,q,h,a in rows if r.is_strong(p) and p['tahmin']!='X']
for k in(2,3,4):
    rep(f'Güçlü, eleme (favori eksiği {k}+ fazla) ELENEN',[x for x in st if x[2]>=k]);rep('   KALAN',[x for x in st if x[2]<k])
