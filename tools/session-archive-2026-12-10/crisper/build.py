import json, sys, csv, re, os, collections, numpy as np
S, OUT = sys.argv[1], sys.argv[2]
os.makedirs(OUT, exist_ok=False)
d=json.load(open(S+'/crisper/full.json')); W=d['words']
db={n:np.load(f'{S}/e47/{n}_db.npy') for n in ['Chad','Lawrence','Steve']}
def norm(w): return re.sub(r"[^a-z\[\]'\-]","",w.lower())
N=[norm(w['w']) for w in W]
def clock(t,sep='.'):
    ms=int(round(t*1000)); return "%02d:%02d:%02d%s%03d"%(ms//3600000,ms//60000%60,ms//1000%60,sep,ms%1000)
def frames(t):  # non-drop 24 fps
    f=int(t*24); s=f//24; return "%02d:%02d:%02d:%02d"%(s//3600,s//60%60,s%60,f%24)
def bleed(a,b):
    i=int(a*50); j=max(int(b*50),i+1)
    L,C,T=(np.percentile(db[k][i:j],75) for k in ['Lawrence','Chad','Steve'])
    return "yes" if L<max(C,T)-10 else "no"
rows=[]
def add(i,j,cat,likely):
    a,b=W[i]['s'],W[j]['e']
    rows.append(dict(start=clock(a),end=clock(b),start_frame=frames(a),end_frame=frames(b),start_s=round(a,3),end_s=round(b,3),
        text=" ".join(w['w'] for w in W[i:j+1]),category=cat,likely_filler=likely,
        confidence=round(min(w['p'] for w in W[i:j+1]),2),possible_other_mic=bleed(a,b),
        context=" ".join(w['w'] for w in W[max(0,i-6):j+7])))
n=len(W); get=lambda k: N[k] if 0<=k<n else ''
for i,w in enumerate(W):
    t=N[i].strip("'"); raw=w['w']
    if t.startswith(('[uh]','[um]')): add(i,i,'um' if t.startswith('[um]') else 'uh','yes')
    elif re.fullmatch(r"h+m+|mm+|mhm|mm-?hmm|uh-?huh|er+|erm",t): add(i,i,'hmm/backchannel','maybe')
    two=(t,get(i+1)); prev=get(i-1)
    if two==('you','know'):
        if prev in ('do','did','if','dont','don\'t','as','that'): l='no'
        elif W[i+1]['w'].endswith(',') or W[i-1]['w'].endswith((',','.')) : l='yes'
        else: l='maybe'
        add(i,i+1,'you know',l)
    elif two==('i','mean'): add(i,i+1,'i mean','yes' if W[i+1]['w'].endswith(',') or (i and W[i-1]['w'].endswith(('.',','))) else 'maybe')
    elif two in (('kind','of'),('sort','of')):
        add(i,i+1,' '.join(two),'no' if prev in ('a','the','what','this','that','some','any','all','same','different','one') else 'maybe')
    elif two==('so','yeah'): add(i,i+1,'so yeah','maybe')
    if t=='like':
        if prev in ('would',"i'd","you'd","we'd","they'd",'i','we','they','look','looks','looked','feel','feels','felt','sound','sounds','sounded'): l='no'
        elif raw.endswith(',') or (i and W[i-1]['w'].endswith(',')): l='yes'
        else: l='maybe'
        add(i,i,'like',l)
    if t in ('basically','actually','literally'): add(i,i,t,'maybe')
    if t=='right' and raw.endswith('?'): add(i,i,'right?','maybe')
    if raw.rstrip('.,?!').endswith('-'): add(i,i,'cut-off word','yes')
    for k in (1,2,3):  # immediate repeats: "the the", "it was a, it was a"
        if i+2*k<=n and N[i:i+k]==N[i+k:i+2*k] and all(N[i:i+k]) and not N[i].startswith('[') and (k==1 or len(set(N[i:i+k]))>1):
            if W[i+k]['s']-W[i+k-1]['e']<1.5:
                add(i,i+k-1,'repetition (first copy)','maybe' if t in ('very','really','no','yeah','drip','so') else 'yes'); break
rows.sort(key=lambda r:(r['start_s'],r['end_s']))
F=list(rows[0])
for name,sel in (('SIB_E47_Lawrence_fillers.csv',rows),('SIB_E47_Lawrence_um_uh.csv',[r for r in rows if r['category'] in ('um','uh')])):
    with open(f'{OUT}/{name}','w',newline='') as f: c=csv.DictWriter(f,F); c.writeheader(); c.writerows(sel)
def srt(path,items):
    with open(path,'w') as f:
        for k,(a,b,t) in enumerate(items,1): f.write(f"{k}\n{clock(a,',')} --> {clock(max(b,a+0.05),',')}\n{t}\n\n")
srt(f'{OUT}/SIB_E47_Lawrence_fillers_markers.srt',[(r['start_s'],r['end_s'],f"{r['category']}: {r['text']}") for r in rows if r['likely_filler']=='yes' and r['possible_other_mic']=='no'])
segs=[];cur=[]
for i,w in enumerate(W):
    cur.append(w)
    if i==n-1 or W[i+1]['s']-w['e']>0.8 or (w['w'].endswith(('.','?','!')) and len(cur)>=6) or len(cur)>=18: segs.append(cur); cur=[]
srt(f'{OUT}/SIB_E47_Lawrence_transcript.srt',[(s[0]['s'],s[-1]['e'],' '.join(w['w'] for w in s)) for s in segs])
open(f'{OUT}/SIB_E47_Lawrence_transcript.txt','w').write(''.join(f"[{clock(s[0]['s'])}] {' '.join(w['w'] for w in s)}\n" for s in segs))
json.dump(d,open(f'{OUT}/SIB_E47_Lawrence_words.json','w'))
c=collections.Counter((r['category'],r['likely_filler']) for r in rows)
for cat,tot in collections.Counter(r['category'] for r in rows).most_common(): print(f"{cat:26s} total {tot:4d}  yes {c[(cat,'yes')]:4d} maybe {c[(cat,'maybe')]:4d} no {c[(cat,'no')]:4d}")
print("rows",len(rows),"possible_other_mic",sum(r['possible_other_mic']=='yes' for r in rows))
