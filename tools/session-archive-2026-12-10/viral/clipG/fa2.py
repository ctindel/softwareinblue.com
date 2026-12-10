import whisperx, sys, numpy as np
a=whisperx.load_audio('w35.wav')
def run(t0,t1,text):
    seg=a[int((t0-3290)*16000):int((t1-3290)*16000)]
    m,meta=whisperx.load_align_model(language_code='en',device='cpu')
    r=whisperx.align([{"text":text,"start":0,"end":len(seg)/16000}],m,meta,seg,'cpu')
    print(' '.join(f"{w['word']}[{w['start']+t0:.3f}-{w['end']+t0:.3f}]" for w in r['word_segments']))
run(3310.3,3324.5,"And I said to myself, like, I want to do that so bad. I want to come back in here. And it was everything that I thought it was gonna be when I walked back in there. Like, I remember standing in front of the call")
run(3296.9,3299.5,"in my life that that actually came true because")
