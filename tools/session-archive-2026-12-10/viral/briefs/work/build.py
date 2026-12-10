import json,re,numpy as np,sys
def T(s):
    m,x=s.split(':'); return int(m)*60+float(x)
def F(t): return f"{int(t//60):02d}:{t%60:05.2f}"
def norm(w): return re.sub(r'(?i)tele ?vert(i|ed)','Televerde',w).replace('Tel Averti','Televerde').replace('Chatubitty','ChatGPT')
def txt(ws): return norm(' '.join(w['w'] for w in ws if not w['w'].startswith('[')))
def clipfile(n):
    d=json.load(open(f'w{n}.json')); ws=d['words']; o=d['offset']; r=np.array(d['rms'])
    med=np.median(r[r>np.percentile(r,40)])
    def near(t,key='s'):
        i=min(range(len(ws)),key=lambda i:abs(ws[i][key]-t)+(10 if ws[i]['w'].startswith('[') else 0))
        d=abs(ws[i][key]-t)
        if d>0.06: print('NEAR',n,round(t,2),ws[i]['w'],ws[i]['s'])
        assert d<0.7,(n,t,ws[i]); return i
    def quiet(lo,hi):
        a=max(0,int((lo-o)/0.02)); b=max(a+1,int(np.ceil((hi-o)/0.02)))
        k=a+int(np.argmin(r[a:b])); db=20*np.log10((r[k]+1e-6)/med); return o+k*0.02+0.01,db
    return ws,near,quiet
def build(n,spec):
    ws,near,quiet=clipfile(n); lo,hi=map(T,spec['range'])
    segs=[];acc=0
    for a,b,who,label in spec['segs']:
        i,j=near(T(a)),near(T(b)); f,l=ws[i],ws[j]
        pe=ws[i-1]['e'] if i else f['s']-0.3; ns=ws[j+1]['s'] if j+1<len(ws) else l['e']+0.3
        cin,d1=quiet(max(min(pe,f['s'])-0.03,f['s']-0.2), f['s']+0.01)
        cout,d2=quiet(l['e']-0.01, min(max(ns,l['e'])+0.03,l['e']+0.25))
        cin=max(cin,lo); cout=min(cout,hi)
        segs.append(dict(i=i,j=j,cin=cin,cout=cout,d1=d1,d2=d2,who=who,label=label,at=acc)); acc+=cout-cin
    total=acc
    def rel(t):
        for s in segs:
            if s['cin']-0.05<=t<=s['cout']+0.05: return s['at']+max(0,t-s['cin'])
        raise SystemExit(f'clip{n}: {F(t)} not in a segment')
    out=[f"# E46 clip {n:02d}: {spec['title']}",'',
     f"Source: SIB_E46_Final.mp4, range {spec['range'][0]} to {spec['range'][1]}. **Length {total:.1f} s** (before any optional filler cuts). Planning only.",'',
     '## Hook card',spec['hook'],'','## Speaker turns',spec['speakers'],'','## Keep segments (in order; Final timecodes)',
     'In/out = cut point (quietest 20 ms next to the word). "tight" = no clear silence there; check by ear and nudge.','']
    for k,s in enumerate(segs,1):
        f,l=ws[s['i']],ws[s['j']]; seg=ws[s['i']:s['j']+1]; words=[w for w in seg if not w['w'].startswith('[')]
        q=lambda d:'pause' if d<-18 else f'tight, {d:.0f} dB'
        out+=[f"### {k}. {F(s['cin'])} - {F(s['cout'])} ({s['cout']-s['cin']:.2f} s) {s['who']}: {s['label']}",
          f"- In {F(s['cin'])} ({q(s['d1'])}); first word \"{txt(words[:4])}\" starts {F(f['s'])}",
          f"- Out {F(s['cout'])} ({q(s['d2'])}); last words \"{txt(words[-4:])}\" end {F(l['e'])}",
          f"- Words: \"{txt(seg)}\""]
        fl=[f"{F(w['as'])}-{F(w['ae'])}" for w in seg if w['w'].startswith('[') and w['w']!='[breath]']
        if fl: out.append(f"- Optional filler cuts (um/uh, approximate): {', '.join(fl)}")
        out.append('')
    out+=['## Cutaways','Style per cutaway_plan_v2.md: hand-drawn marker layers on paper tint #DCE8FB, navy outlines, same lead character; words are Fusion Text+ only; no company names or logos in art; hard cuts; speaker audio and captions continue; keep key content out of the bottom 30%.','']
    cs=0;anim=0;prev=None
    for k,(a,b,kind,desc) in enumerate(spec['cuts'],1):
        i,j=near(T(a)),near(T(b),'e'); t0,t1=rel(ws[i]['s']),rel(ws[j]['e']); dur=t1-t0; cs+=dur; anim+=kind=='ANIMATED'
        if t0<5: print('WARN early',n,k,t0)
        if prev is not None and t0-prev<2.4: print('WARN gap',n,k,round(t0-prev,2))
        if total-t1<2: print('WARN late',n,k,round(total-t1,2))
        prev=t1
        out+=[f"{k}. **{kind}**, clip {t0:.1f}-{t1:.1f} s ({dur:.1f} s), Final {F(ws[i]['s'])}-{F(ws[j]['e'])}, on \"{txt(ws[i:j+1])}\"",f"   {desc}"]
    out+=['',f"Cutaway total {cs:.1f} s = {100*cs/total:.0f}% of runtime; {anim} of {len(spec['cuts'])} animated.",'','## Notes and uncertainties']
    out+=['- '+x for x in spec['notes']]
    out+=['- Word times come from a fresh CrisperWhisper pass on the Final audio plus wav2vec2 forced alignment; not checked by ear. Starts after pauses can be off by up to about 0.4 s. Re-align on the cut timeline before captioning.',
          '- Company spelling normalised to "Televerde" (ASR writes it several ways).']
    s='\n'.join(out)+'\n'
    assert '[redacted]' not in s.lower(); assert '[name redacted]' not in s.lower() and 'it was magic' not in s.lower()
    open(f'../clip{n:02d}.md','w').write(s)
    print(n,f'{total:.1f}s cut {100*cs/total:.0f}% anim {anim}/{len(spec["cuts"])}')
J='Jenny (guest)'
specs={
2:dict(title='The SDR seat',range=('6:36','8:30.5'),
 hook='"The SDR job nobody quits" (master-list overlay).\n**Not literally true: needs owner OK before render.** She cites 11% unplanned attrition. Recommended replacement: "SDRs who stay four and a half years".',
 speakers='Chad (host) asks segment 1; Jenny answers segments 2-6.',
 segs=[('7:31.65','7:34.78','Chad (host)','the question'),
  ('7:42.61','7:50.06','Jenny','high attrition seat'),
  ('7:50.48','7:56.66','Jenny','even positive attrition is attrition'),
  ('7:57.30','8:02.57','Jenny','nobody stays an SDR'),
  ('8:03.39','8:15.73','Jenny','four and a half year tenure'),
  ('8:18.10','8:30.02','Jenny','11% and graduation dates (ending)')],
 cuts=[('7:48.40','7:49.88','ANIMATED','A desk chair spins like a revolving door while simple figures sit, stand and leave; text "HIGH ATTRITION" pops.'),
  ('7:57.30','8:00.90','ANIMATED','A career road draws on; a small SDR desk is one stop and the walker keeps going past it toward further signposts.'),
  ('8:09.50','8:11.02','ANIMATED','Calendar pages flip and a counter ticks up to "4.5 YEARS" beside the same character at her desk.'),
  ('8:19.88','8:22.59','STATIC','A ring of 11 seats out of 100 shaded, big hand-drawn "11%"; slow push-in. Label "unplanned attrition".'),
  ('8:25.60','8:27.68','STATIC','A wall calendar with several dates circled in yellow and tiny graduation caps on them.')],
 notes=['Ending: the transcript tags "graduation dates" as the host, but it reads as the end of Jenny\'s sentence; check by ear whether the host speaks over it.',
  'The last word "dates" ends about 08:30.3, 0.3 s past the 8:30 range end and before clip 3 starts at 8:31.',
  '"maybe eleven percent" has overlapping aligner times (about 08:19.9-08:21.6); do not cut inside it.',
  'The aligner places "where our staff is located" across 08:12.4-08:16.2 with uneven word times; check the out point of segment 5.']),
3:dict(title='Why she went for the money',range=('8:31','11:28'),
 hook='"Televerde graduates recidivism rate is 6% compared to 40-45% nationwide" (master-list overlay).\n**Contradicts the audio: needs owner OK before render.** She says "less than 6%" against "somewhere between 45 and 60 percent", hedged with "I think". Recommended replacement: "Under 6% go back to prison".',
 speakers='Jenny only (the host follow-ups at 08:43-08:54 and 10:42-10:54 are dropped).',
 segs=[('8:32.27','8:39.94','Jenny','opening line'),
  ('9:05.87','9:06.92','Jenny','highest paying job (skips the "pr-" restart)'),
  ('9:07.84','9:18.70','Jenny','save for release'),
  ('9:23.77','9:28.14','Jenny','money locked until release'),
  ('9:41.78','9:47.39','Jenny','$250 check and a prison ID'),
  ('10:33.88','10:41.81','Jenny','recidivism numbers'),
  ('10:57.96','11:01.65','Jenny','went for the money'),
  ('11:25.86','11:27.54','Jenny','that changed (ending)')],
 cuts=[('9:05.87','9:09.18','STATIC','Hand-drawn pay envelope with a yellow ribbon, "HIGHEST PAYING JOB".'),
  ('9:12.21','9:15.75','ANIMATED','Coins drop one by one into a jar that has a small padlock; text "FOR RELEASE".'),
  ('9:44.59','9:46.67','ANIMATED','A paper check "$250" and a blank ID card slide onto an empty table and land with a small bounce.'),
  ('10:38.56','10:41.81','ANIMATED','Two bars draw on: tall "45-60% US (her estimate)" and tiny "under 6% graduates".')],
 notes=['No clear silence between "because" and "the Department" (segment 5 in point): check by ear.',
  'Aligner times around 10:57.1-10:58.0 are out of order ("had the opportunity"), so segment 7 starts at "opportunity": it opens mid-sentence. If that sounds clipped, start at "when I had" about 10:56.9.',
  'Ending "but that changed pretty quickly once I started" is a deliberate open loop; the range ends at 11:28.',
  'The same recidivism stat also closes master pick 8 (H).']),
4:dict(title='You were wearing orange',range=('12:52','13:31'),
 hook='"You were wearing orange" (written; her words at about 13:09). Avoids implying a particular person: the line is her hypothetical "you".',
 speakers='Jenny only (a laugh at about 13:05.5).',
 segs=[('12:53.09','13:03.64','Jenny','alumni return at New Hire'),
  ('13:05.87','13:30.03','Jenny','you sat here (ending)')],
 cuts=[('12:59.60','13:01.02','STATIC','A woman at the front of a small classroom, a dotted career path behind her.'),
  ('13:08.45','13:09.98','ANIMATED','An orange sweatshirt shape pops onto an empty chair, boil wiggle.'),
  ('13:12.96','13:14.56','ANIMATED','A path of stepping stones draws on from a classroom chair up to a boardroom table.'),
  ('13:20.68','13:24.46','ANIMATED','Thought clouds bloom above the seated figure one by one, then drift out of reach.')],
 notes=['Under the 45 s target: the given range only holds about 38 s of usable speech. Extending it is the owner\'s call.',
  'ASR hears "where we were sitting" near 12:56; it may be "where you were sitting". Check by ear before captioning.',
  'The earlier transcript dropout near 13:22 is filled by this pass ("no freaking clue how you\'re gonna get there"); confirm by ear. "freaking" is audible.']),
5:dict(title='She smashes her quota',range=('14:31','17:10'),
 hook='"She smashes her quota every time" (master-list overlay). Her words are "all the time"; recommended literal version: "She smashes her quota all the time".',
 speakers='Jenny only (Steve\'s question at 14:31-14:53 and reaction after 17:08 are dropped).',
 segs=[('16:21.66','16:29.15','Jenny','aligned to the top seller'),
  ('16:31.22','17:07.85','Jenny','why she is great (ending)')],
 cuts=[('16:27.23','16:29.15','STATIC','Two characters side by side at desks with headsets, a small globe between them.'),
  ('16:36.19','16:37.89','STATIC','Warm doodle of a mentor handing the lead character a headset.') ,
  ('16:44.36','16:45.80','ANIMATED','A paper plane loops smoothly along a drawn line, text "EFFORTLESS".'),
  ('16:51.24','16:53.70','ANIMATED','A winding conversation path with speech bubbles drawing on; she steers a small boat along it.'),
  ('16:59.33','17:01.06','ANIMATED','Puzzle pieces click together, text "SOLVE PROBLEMS".')],
 notes=['The master description is "how managers coach"; this cut instead uses the top-seller story that the overlay refers to. The coaching answer (14:54-15:33) is process detail and is dropped. Owner may prefer otherwise.',
  'Her name ("Her name is Alicia Rasta", 16:29.75-16:30.92) is cut because the spelling is unverified.',
  'In point of segment 1 follows "And then" with almost no gap: check by ear.',
  '"you know what I mean" after 17:08.07 is trimmed.']),
6:dict(title='Her program manager is incarcerated',range=('19:43','20:27'),
 hook='"Her program manager is incarcerated." (written; matches "her program manager" and "She\'s incarcerated").',
 speakers='Jenny only.',
 segs=[('19:43.11','19:49.82','Jenny','cold open: they are shocked'),
  ('19:50.78','20:10.80','Jenny','why is Julie not coming, and the reveal'),
  ('20:12.72','20:15.87','Jenny','mic drop moment'),
  ('20:18.09','20:20.36','Jenny','critical function (ending)')],
 cuts=[
  ('19:52.34','19:54.07','ANIMATED','A dinner table sets itself; one chair stays empty with a yellow outline.'),
  ('20:03.47','20:05.63','STATIC','The empty chair again with a small question mark above it.'),
  ('20:08.62','20:09.58','ANIMATED','Hard stop: the dinner plate and fork freeze and a big "?!" pops (no prison imagery).'),
  ('20:13.18','20:15.77','ANIMATED','A hand-drawn microphone drops and bounces, text "MIC DROP".')],
 notes=['Under the 45 s target: the range holds only about 44 s and the closing stumbles are cut.',
  'Names are ASR guesses: "Julie" and the client name after "she can\'t go with us" (heard as "Marianne"). Do not put either on a card until confirmed. Confirm with the owner that naming an incarcerated person in a promoted clip is acceptable.',
  'Segment 2 is the longest unbroken stretch; keep it whole.',
  'The ending drops "they realize where that they\'re sitting"; the last word is "business". Its aligner times overlap (20:20.4-20:21.2), so check the final out point by ear.']),
7:dict(title='Sales training behind bars',range=('21:35','23:41'),
 hook='"Sales training behind bars" (master-list overlay).',
 speakers='Steve (host) asks segment 1; Jenny answers the rest.',
 segs=[('21:45.06','21:51.56','Steve (host)','the question'),
  ('22:06.84','22:10.93','Jenny','massive restrictions'),
  ('22:21.27','22:24.95','Jenny','strict internet rules'),
  ('22:37.96','22:43.53','Jenny','whole internet blacklisted'),
  ('22:43.85','22:49.00','Jenny','whitelisting client sites'),
  ('22:54.35','22:55.19','Jenny','but for personal learning'),
  ('22:56.57','23:12.76','Jenny','books, donations, read more than ever (ending)')],
 cuts=[('22:07.98','22:10.93','STATIC','A laptop wrapped in a loose chain doodle with a padlock.'),
  ('22:39.28','22:40.58','ANIMATED','A globe is crossed out stroke by stroke, text "BLOCKED".'),
  ('22:45.85','22:49.00','ANIMATED','Web page cards queue up; green checks stamp them one at a time and a gate opens.'),
  ('22:59.80','23:03.16','ANIMATED','Books drop and stack beside the lead character.')],
 notes=['One sentence about 22:26-22:36 names a company that must not appear in any clip; it and its surrounding sentence are cut entirely. Do not widen segments 3 or 4 into 22:25.8-22:37.9.',
  'Segment 1 ends at "technology"; the aligner stretches words around 21:46-21:48, so check that join by ear.',
  'The range end (23:41) clips "network", so the clip ends at 23:12.8 on "locked up", the stronger line.',
  '"ChatGPT"/"Google" appear only in the host lead-in, which is not kept.']),
}
for n in (int(a) for a in sys.argv[1:]): build(n,specs[n])
