import numpy as np, wave, re, json
SR=16000
PROMPT="Umm, so, uh, I was, like, you know... er, ah, hmm. I- I mean, it's, um, it's kind of, uh, like that. Mm-hmm. Uh, yeah, so, um,"
def load(p):
    w=wave.open(p); return np.frombuffer(w.readframes(w.getnframes()),np.int16).astype(np.float32)/32768
def chunks(x,maxlen=28.0,maxgap=1.5,thr=0.35):
    from faster_whisper.vad import get_speech_timestamps, VadOptions
    sp=get_speech_timestamps(x,VadOptions(threshold=thr,min_silence_duration_ms=200,speech_pad_ms=200,min_speech_duration_ms=80,max_speech_duration_s=maxlen))
    out=[]
    for s in sp:
        a,b=s['start']/SR,s['end']/SR
        if out and a-out[-1][1]<maxgap and b-out[-1][0]<=maxlen: out[-1][1]=b
        else: out.append([a,b])
    return out
def mlx(x,prompt=PROMPT,**kw):
    import mlx_whisper
    return mlx_whisper.transcribe(x,path_or_hf_repo='mlx-community/whisper-large-v3-mlx',language='en',word_timestamps=True,condition_on_previous_text=False,initial_prompt=prompt,**kw)
def chunked(x,cks,prompt=PROMPT):
    segs=[]
    for a,b in cks:
        r=mlx(x[int(a*SR):int(b*SR)],prompt)
        for s in r['segments']:
            d=b-a
            ws=[{'w':w['word'].strip(),'s':round(a+min(w['start'],d),3),'e':round(a+min(w['end'],d),3),'p':round(float(w['probability']),3)} for w in s.get('words',[])]
            if ws: segs.append({'chunk':[a,b],'words':ws,'cr':s['compression_ratio'],'lp':s['avg_logprob'],'nsp':s['no_speech_prob']})
    return segs
def norm(w): return re.sub(r"[^a-z'\-]",'',w.lower()).strip("-'")
def counts(words):
    t=' '+' '.join(norm(w) for w in words)+' '
    um=sum(bool(re.fullmatch(r"u+m+|u+h+|e+r+m*|a+h+|h+m+|m+h*m*|uh-huh|mm-hmm|mhm",norm(w))) for w in words)
    d={'um/uh':um,'like':t.count(' like '),'you know':t.count(' you know '),'i mean':t.count(' i mean '),'repeat':sum(norm(a)==norm(b) for a,b in zip(words,words[1:])),'words':len(words)}
    return d
