import subprocess, wave, numpy as np, itertools, re, sys
from crisperwhisper import CrisperWhisperModel
S="/Users/ctindel/Documents/Business/Software_in_Blue/Episode46/editor/source/streamyard/local/SIB_E46_sy_local_jenny_audio.wav"
m=CrisperWhisperModel("large", backend="transformers", device="mps")
def asr(path):
    w=wave.open(path); x=np.frombuffer(w.readframes(w.getnframes()),np.int16).astype(np.float32)/32768
    return m.transcribe(x, sr=16000, language="en").text
def test(fa,fb,tag):
    a=fa/30.0; b=fb/30.0; st=a-6.0; en=b+6.0; d=0.02
    f=f"[0:a]atrim={st}:{a},asetpts=PTS-STARTPTS[a];[0:a]atrim={b-d}:{en},asetpts=PTS-STARTPTS[b];[a][b]acrossfade=d={d}:c1=tri:c2=tri[o]"
    subprocess.run(["ffmpeg","-v","error","-y","-i",S,"-filter_complex",f,"-map","[o]","-ac","1","-ar","16000","tmp_c.wav"])
    t=asr("tmp_c.wav"); print(tag,fa,fb,"|",t,flush=True); return t
for fa in (98655,98656,98657,98658,98659,98660):
    test(fa,98667,"C1")
