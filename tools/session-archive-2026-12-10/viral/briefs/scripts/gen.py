import json,wave,numpy as np
D='/private/tmp/claude-501/s/030431507006/scratchpad/viral/briefs/'
OFF={8:1526,9:1598,10:1755,11:2007,12:2510}
def tc(t): m,s=divmod(t,60); return f"00:{int(m):02d}:{s:06.3f}"
FIX={'celebrity':'Televerde','TeleVerti,':'Televerde,','Televerti,':'Televerde,','Televerti':'Televerde','ChatGPD':'ChatGPT'}
def load(n):
    w=json.load(open(D+f'work/c{n:02d}.json'))
    a=wave.open(D+f'work/c{n:02d}.wav'); x=np.frombuffer(a.readframes(a.getnframes()),np.int16)/32768.0
    return w,x
def db(x,n,t):
    i=int((t-OFF[n])*16000); s=x[max(i-160,0):i+160]
    return 20*np.log10(np.sqrt((s**2).mean())+1e-6)
def quiet(x,n,a,b):
    g=np.arange(a,max(b,a)+1e-6,0.01); v=[db(x,n,t) for t in g]; k=int(np.argmin(v)); return float(g[k]),v[k]
def seg(n,w,x,first,last):
    i=min(range(len(w)),key=lambda k:abs(w[k]['start']-first)); j=min(range(len(w)),key=lambda k:abs(w[k]['end']-last))
    s,e=w[i]['start'],w[j]['end']
    pe=w[i-1]['end'] if i else s-0.2; ns=w[j+1]['start'] if j+1<len(w) else e+0.25
    tin,din=quiet(x,n,max(s-0.2,min(pe,s)-0.02),s+0.02)
    tout,dout=quiet(x,n,e-0.02,min(e+0.25,max(ns,e)+0.04))
    words=[FIX.get(k['word'],k['word']) for k in w[i:j+1]]
    return dict(i=i,j=j,tin=tin,tout=tout,din=din,dout=dout,words=words,gin=s-pe,gout=ns-e)
def build(n,c):
    w,x=load(n)
    sp=np.percentile([20*np.log10(np.sqrt((x[k:k+320]**2).mean())+1e-6) for k in range(0,len(x)-320,320)],80)
    segs=[]; t=0
    for first,last,spk in c['segs']:
        g=seg(n,w,x,first,last); g['spk']=spk; g['clip']=t; t+=g['tout']-g['tin']; segs.append(g)
    total=t
    def ct(src):
        for g in segs:
            if g['tin']-0.05<=src<=g['tout']+0.05: return g['clip']+src-g['tin']
        raise ValueError((n,src))
    L=[f"# SIB E46 clip {n}: edit brief","",f"Planning only. Source: SIB_E46_Final.mp4, given range {c['range']}. Length **{total:.1f} s** ({int(round(total*30))} f at 30 fps), {len(segs)} keep-segments.",""]
    L+=["## Hook card","",f"**{c['hook']}**","",c['check'],"","## Keep-segments (Final timecodes)",""]
    L+=["In/out are the quietest 10 ms near the first/last word edge. `TIGHT` = no real pause there: check by ear and use a 20 ms crossfade.",""]
    for k,g in enumerate(segs,1):
        def mark(d,gap): return "pause ok" if d<sp-18 or gap>=0.2 and d<sp-12 else f"TIGHT ({d:.0f} dBFS, gap {max(gap,0):.2f} s)"
        L+=[f"### {k}. {g['spk']} | {tc(g['tin'])} - {tc(g['tout'])} | {g['tout']-g['tin']:.2f} s | clip {g['clip']:.2f}-{g['clip']+g['tout']-g['tin']:.2f}",
            f"- IN on \"{' '.join(g['words'][:6])}\" ({mark(g['din'],g['gin'])})",
            f"- OUT on \"{' '.join(g['words'][-6:])}\" ({mark(g['dout'],g['gout'])})",
            f"- Text: {' '.join(g['words'])}",""]
    L+=["## Speaker turns","","| Clip time | Speaker |","|---|---|"]
    prev=None; turns=[]
    for g in segs:
        if g['spk']!=prev: turns.append([g['clip'],g['clip']+g['tout']-g['tin'],g['spk']]); prev=g['spk']
        else: turns[-1][1]=g['clip']+g['tout']-g['tin']
    L+=[f"| {a:.2f}-{b:.2f} | {s} |" for a,b,s in turns]
    L+=["","## Cutaways","","| # | Type | Clip time | Spoken words | Concept (no words or company names in the art) |","|---|---|---|---|---|"]
    tot=0; anim=0; prevb=None; gaps=[]
    for k,(a,b,typ,concept) in enumerate(c['cuts'],1):
        A,B=ct(a),ct(b); tot+=B-A; anim+=typ=='ANIMATED'
        if prevb is not None: gaps.append(A-prevb)
        prevb=B
        sw=' '.join(FIX.get(o['word'],o['word']) for o in w if o['start']>=a-0.05 and o['end']<=b+0.05 and any(g['tin']-0.05<=o['start']<=g['tout'] for g in segs))
        L.append(f"| {k} | {typ} | {A:.2f}-{B:.2f} ({B-A:.1f} s) | \"{sw}\" | {concept} |")
    L+=["",f"Cutaway time {tot:.1f} s = {100*tot/total:.0f}% of runtime; {anim} of {len(c['cuts'])} animated. Shortest speaker gap between cutaways {min(gaps):.1f} s; ends on the face ({total-prevb:.1f} s).",
        "Style: as cutaway_plan_v2.md (marker style, shared prompt prefix, same lead character in navy blazer, bun, yellow scarf; text only as Fusion Text+; hard cuts in and out).",""]
    L+=["## Notes and concerns",""]+[f"- {s}" for s in c['notes']]+["- Word times: CrisperWhisper (large) on the Final audio, not forced-aligned; expect about +-0.1 s. Snap by waveform before cutting. Caption spelling uses 'Televerde'. No transcript dropout inside this range.",""]
    open(D+f'clip{n:02d}.md','w').write('\n'.join(L))
    tight=sum('TIGHT' in l for l in L)
    print(n,f"total {total:.1f} cut% {100*tot/total:.0f} anim {anim}/{len(c['cuts'])} mingap {min(gaps):.1f} end {total-prevb:.1f} tightlines {tight}")
J='Jenny'
C={}
C[8]=dict(range='00:25:29-00:26:07',hook='Prison is a for-profit business',
check="Claim check: this is Jenny's stated opinion (\"the prison system in the United States is a for-profit business\"), said twice. As a bare statement of fact it is **not literally true for every prison** (most US prisoners are held in publicly run facilities). Recommend showing it in quotes with her name. Owner-set text, so not changed here.",
segs=[(1530.66,1532.50,J),(1533.38,1547.12,J),(1547.72,1552.28,J),(1552.50,1557.82,'Chad (host)'),(1558.00,1558.98,J),(1560.72,1567.06,J)],
cuts=[(1535.24,1537.52,'ANIMATED',"A revolving door in a plain wall: the same simple figure goes out and comes straight back in, loop arrow draws on."),
(1547.72,1550.00,'ANIMATED',"Hand-drawn coins drop one by one into a jar shaped like a barred building; jar fill rises."),
(1553.38,1555.11,'ANIMATED',"A magnifying glass sweeps over a hand-drawn chart as the line draws on."),
(1562.82,1564.42,'ANIMATED',"A grid of 100 small figures; 6 turn yellow while Fusion text counts up to 'under 6%'.")],
notes=["Below the 45 s target: the whole given range is only 38 s. A tighter option starting at 00:25:42.780 (\"No matter how you slice it\") is a stronger opener but only about 24 s. In that option drop cutaway 1.",
"Dropped: second \"which is\" stumble and \"We have tons of data.\"",
"Ends on \"once they graduate\". The better comparison (national rate 45-50%) starts at 26:07, outside the range; owner could allow an extension to about 26:11.",
"ASR heard 'celebrity program'; the words are 'Televerde program' (confirmed by the episode transcript).",
"'Less than 6%' is her figure for program graduates; keep it attributed. Owner clip 3 uses the same stat."])
C[9]=dict(range='00:26:41-00:28:22',hook='Why not a program for men?',
check="Claim check: the host asks exactly this (\"Is there a similar thing for men?\") and Jenny explains why her company stayed with women. A question, so no factual claim. It does not mean no men's programs exist; she says men's prisons already offer trades programming.",
segs=[(1601.54,1606.16,'Chad (host), \"Yes.\" is Jenny'),(1619.84,1633.88,J),(1636.45,1645.38,J),(1654.50,1665.72,J),(1667.28,1675.62,J)],
cuts=[(1623.44,1626.04,'ANIMATED',"Two hand-drawn buildings side by side; tangled scribble lines build up over the left one."),
(1639.99,1642.06,'ANIMATED',"A big padlock snaps shut over a door; the desk phones beside it stop ringing."),
(1657.52,1662.28,'ANIMATED',"A fan of trade tools (hammer, plug, wrench, hard hat) pops out one by one."),
(1664.32,1665.72,'STATIC',"A nearly empty toolbox with one small item, the lead character looking in."),
(1669.24,1671.66,'STATIC',"A hand-drawn growing sprout turning into a small tree with desks on its branches.")],
notes=["Cut: host's trades ramble, \"based on race, based on those types of things\" (sensitive and adds nothing; keep only if the owner wants it verbatim), Steve's interjections, and the female-voices tangent after 27:56. Cutting the race sentence changes how she explains 'harder to coexist', so owner should confirm.",
"Ends on her question \"what do the women have?\", before the given end of 28:22.",
"Jim Hooker is named in the audio; do not put the name in art.",
"The \"Yes.\" at 26:44 is labelled Chad in the transcript but is the answer to his question; verify by eye."])
C[10]=dict(range='00:29:18-00:31:50',hook='They want human SDR quality with AI prices',
check="Claim check: she says \"they want SDR, human SDR quality leads at AI prices\". The card drops \"leads\" and changes \"at\" to \"with\"; 'they' is the companies she sells to, in her experience. Faithful but not verbatim. Verbatim alternative: \"They want human SDR quality leads at AI prices\".",
segs=[(1792.96,1799.08,J),(1804.38,1807.16,J),(1810.24,1822.86,J),(1854.98,1864.72,J),(1874.31,1884.97,J),(1895.52,1910.28,J)],
cuts=[(1804.38,1807.16,'ANIMATED',"A friendly robot holds out a sales flyer; a hand rises and blocks it."),
(1814.00,1817.00,'ANIMATED',"A knotted ball of lines between two office figures; a small robot tries to untie it and tangles more."),
(1861.42,1864.72,'ANIMATED',"A desk phone with a long queue of speech bubbles, each stamped with a drawn X in turn."),
(1878.18,1879.18,'STATIC',"A robot dropped into an empty desk chair wearing a headset."),
(1880.52,1883.08,'ANIMATED',"A wall calendar whose meeting stars fall off one by one."),
(1904.18,1906.72,'ANIMATED',"Price tag and gold star on a seesaw: tiny tag, huge star.")],
notes=["PROFANITY: \"worth a shit\" is in the second sentence. Bleep or mute it and mask the caption if platforms or owner require; otherwise it is the strongest line.",
"Host question (29:18-29:52) and Chad's two interjections are cut, so the clip opens on Jenny repeating the question.",
"Dropped \"how could you possibly understand ... being a bot\" (30:33): no clean pause to cut out of it.",
"The last word \"role.\" ends about 0.3 s past 31:50; this is the owner's closing quote, so keep it."])
C[11]=dict(range='00:33:30-00:35:05',hook='Steve stumps an AI SDR',
check="Claim check: **NOT literally true.** Steve says \"a human reached out to me on LinkedIn\" who was selling an AI SDR service; Steve stumped the human seller, not an AI SDR. Recommended replacement for owner approval: \"Steve stumps an AI SDR salesman\".",
segs=[(2012.52,2045.66,'Steve (host)'),(2046.40,2049.94,'Chad (host), verify'),(2050.90,2054.30,'Steve'),(2062.42,2067.18,'Chad or Steve, verify'),(2071.30,2072.68,'Steve')],
cuts=[(2015.36,2017.12,'STATIC',"A calendar with six pages flipped and a speech bubble with a spark."),
(2018.58,2020.06,'ANIMATED',"A salesman figure unrolls a poster of a smiling robot."),
(2028.15,2032.12,'ANIMATED',"The salesman points at the robot; a question arrow draws from the robot's empty chair back to him."),
(2039.12,2042.46,'ANIMATED',"The salesman cranks a hand-turned machine meant to be automatic."),
(2062.42,2064.34,'ANIMATED',"A small robot secretly pressing send; an envelope flies out.")],
notes=["Repeated \"He had no comeback.\" is in the source; keep for comic beat or trim the second (2035.36-2036.34).",
"Steve says LinkedIn first and later \"an email in my inbox\"; both are his words.",
"Speakers: the transcript labels 34:22 (\"I wonder if that email came from his bot\") as Steve although the reply logic suggests Chad. Verify on the video before placing name tags.",
"Cut: \"like only real experience\" lead-in, the long email story, and the cold-call tangent after 34:39."])
C[12]=dict(range='00:41:53-00:42:45',hook='Top seller. Missed her award. In prison.',
check="Claim check: \"Top seller\" is **not literally stated**. She says her friend was \"absolutely killing it\" and the CRO had a plaque and award with her name; no rank or title is given. \"Missed her award\" (she could not go) and \"In prison\" (\"incarcerated\") are supported. Literal alternative for owner approval: \"Won an award. Couldn't go. In prison.\"",
segs=[(2514.14,2531.62,J),(2539.88,2542.74,J),(2544.28,2549.40,J),(2549.74,2554.92,J),(2555.88,2565.48,J)],
cuts=[(2517.42,2521.64,'ANIMATED',"A hand-drawn sales chart line shoots upward past the frame; headset lead character."),
(2526.46,2528.64,'ANIMATED',"A blank plaque pops in with a burst of sparkles (no name on it)."),
(2529.78,2531.62,'STATIC',"An award on an empty chair at a banquet table."),
(2547.58,2549.40,'ANIMATED',"A surprised man in a suit, question marks drawing on around his head."),
(2558.54,2560.26,'ANIMATED',"A small chip on the lead character's shoulder grows into wings.")],
notes=["NAME: \"where is [name]\" through \"keep hearing about?\" (about 42:13.9-42:19.3) is removed from audio and captions. Never put the name in hook, art, title, description or file names. Listen to join 1 to 2 to confirm no fragment of it remains.",
"Under the 45 s target: removing the name leaves about this much of a 52 s range.",
"President's Club is spoken; draw no logo or lettering.",
"Privacy: a real incarcerated person's story; owner may want the guest's OK."])
for n,c in C.items(): build(n,c)
