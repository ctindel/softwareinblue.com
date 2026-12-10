# cut list for SIB_E46 viral1 (clip G). local = Jenny feed time; final = Final-timeline time (local - 351.853)
import csv
OFF=351.853
rows=[
 # feed,local_start,local_end,category,likely,conf,mode,cover,note
 ("jenny",3288.4667,3288.9000,"cut-off word","yes",0.84,"conservative","punch-in 106% from the cut","'th-' false start between 'detailed' and 'scenarios'; spectrogram shows voiced 'th-' 3288.56-3288.80 then 0.4 s silence"),
 ("jenny",3285.9000,3286.0000,"like","maybe",0.99,"aggressive","none (clip start trim)","leading 'Like' of the hook sentence: clip opens on 'I daydream'; trimmed by choosing the start, not a cut"),
 ("jenny",3297.60,3297.74,"repetition (first copy)","yes",0.49,"aggressive","punch-in","'that that actually' (final 2945.76-2945.90); word timing ambiguous, 60-100 ms gap, left in"),
 ("jenny",3311.4,3311.6,"like","maybe",0.87,"aggressive","punch-in","'I said to myself, like, I want' (final 2959.52); would need a reviewed cut"),
 ("jenny",3319.7,3319.9,"like","maybe",0.87,"aggressive","punch-in","'walked back in there. Like, I remember' (final 2967.84)"),
]
w=csv.writer(open('SIB_E46_viral1_cuts.csv','w'))
w.writerow("feed,local_start_s,local_end_s,final_start_s,final_end_s,category,likely_filler,confidence,mode,applied,cover_used,new_timeline_time_s,note".split(","))
for f,a,b,c,l,cf,m,cov,n in rows:
    applied = "yes" if m=="conservative" else "no"
    newt = "2.467" if applied=="yes" else ""
    w.writerow([f,a,b,round(a-OFF,3),round(b-OFF,3),c,l,cf,m,applied,cov,newt,n])
