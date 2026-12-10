import sys
sys.path.insert(0,'.')
from edl import SEGF
S="/Users/ctindel/Documents/Business/Software_in_Blue/Episode46/editor/source/streamyard/local/"
IN={"steve":S+"SIB_E46_sy_local_steve_audio.wav","jenny":S+"SIB_E46_sy_local_jenny_audio.wav"}
d=0.02
def script(tail=0.0,post="",raw=False):
    f=[]
    for i,(feed,a,b,l) in enumerate(SEGF):
        a2=a/30.0-(d if i>0 else 0); idx=0 if feed=="steve" else 1
        f.append(f"[{idx}:a]atrim={a2:.4f}:{b/30.0:.4f},asetpts=PTS-STARTPTS[s{i}]")
    c="[s0]"
    for i in range(1,len(SEGF)):
        f.append(f"{c}[s{i}]acrossfade=d={d}:c1=tri:c2=tri[x{i}]"); c=f"[x{i}]"
    if tail:
        f.append(f"[1:a]atrim=3326.0:{3326.0+tail:.3f},asetpts=PTS-STARTPTS[rt]"); f.append(f"{c}[rt]concat=n=2:v=0:a=1[xt]"); c="[xt]"
    if raw: f.append(f"{c}pan=mono|c0=0.5*c0+0.5*c1[o]")
    else: f.append(f"{c}pan=stereo|c0=0.5*c0+0.5*c1|c1=0.5*c0+0.5*c1,highpass=f=70,acompressor=threshold=-26dB:ratio=3:attack=10:release=150:makeup=4,loudnorm=I=-14:TP=-1.5:LRA=7{post}[o]")
    return ';'.join(f)
if __name__=="__main__":
    open('af_raw.txt','w').write(script(raw=True))
    tot=sum(b-a for _,a,b,_ in SEGF)/30.0
    open('af_V.txt','w').write(script(0.1))
    open('af_H.txt','w').write(script(0.3,f",afade=t=out:st={tot:.3f}:d=0.3,apad=pad_dur=1.0"))
    print(tot)
