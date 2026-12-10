import sys,time,json; S=sys.argv[1]; sys.path.insert(0,S); from lib import *
x=load(f'{S}/Lawrence.wav')[1200*SR:1380*SR]
res={}
def rep(n,words,t):
    res[n]=words; print(n,counts(words),f'{time.time()-t:.0f}s',flush=True)
W=lambda r:[w['word'].strip() for s in r['segments'] for w in s.get('words',[])]
t=time.time(); rep('A_noprompt_full',W(mlx(x,None)),t)
t=time.time(); rep('B_prompt_full',W(mlx(x)),t)
for n,ml,p in [('C_chunk28_noprompt',28,None),('D_chunk28',28,PROMPT),('E_chunk14',14,PROMPT),('F_chunk28_altprompt',28,"Um, uh, um, uh, hmm, uh, um.")]:
    t=time.time(); rep(n,[w['w'] for s in chunked(x,chunks(x,ml),p) for w in s['words']],t)
json.dump(res,open(f'{S}/test.json','w'))
for n,w in res.items(): print('\n##',n,'\n',' '.join(w[:200]))
