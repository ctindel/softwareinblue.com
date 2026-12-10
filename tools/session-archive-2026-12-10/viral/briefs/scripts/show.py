# words with pause-before; line break at pauses >=0.25 s
import json,sys
w=json.load(open(sys.argv[1])); prev=w[0]['start']; line=[]
for k in w:
    g=k['start']-prev
    if g>=0.25 and line: print(' '.join(line)); line=[f"<{g:.2f}>"]
    line.append(f"{k['word']}[{k['start']-0:.2f}-{k['end']:.2f}]"); prev=k['end']
print(' '.join(line))
