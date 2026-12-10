import json,sys,re
n=sys.argv[1]; d=json.load(open(f'w{n}.json')); o=d['offset']
tr=[]
for l in open('../../../e46_transcript.txt'):
    m=re.match(r'\[(\d+):(\d+)\] (\w+): ',l)
    if m: tr.append((int(m[1])*60+int(m[2]),m[3][-2:]))
def spk(t):
    s='?'
    for a,b in tr:
        if a<=t+0.6: s=b
    return s
line=[];prev=None
def fl():
    if line: 
        a=line[0]['s']; print(f"{int(a//60)}:{a%60:05.2f} [{spk(a)}] "+' '.join(f"{w['w']}<{w['s']%60:.2f}-{w['e']%60:.2f}>" for w in line)); line.clear()
for w in d['words']:
    if prev and (w['s']-prev['e']>0.3 or prev['w'][-1:] in '.?!' or len(line)>14): fl()
    line.append(w);prev=w
fl()
