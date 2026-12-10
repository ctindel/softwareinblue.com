# Ep46 viral-clip recon

## 1. Files (ffprobe)
Final: 1920x1080, 30 fps, h264, 3608.70 s, aac 2ch 48 kHz. Locals (chad/steve/jenny video): 1280x720, 30 fps, h264, 4483.78/4483.72/4483.53 s, aac 2ch 48 kHz. Local wavs: pcm_s16le 2ch 48 kHz, same durations.

**Sync.** The Final is an edited cut of the raw recording: 60.1 min against 74.7 min of local feeds. The offset (local time minus Final time) is NOT constant. At the start both Chad and Steve give +8.67 s, so those two agree within 20 ms. After that it grows in steps, from +28 s at 140 s to +524 s at 3480 s. Each step is a jump cut in the Final. Cross-correlation (sum of the 3 locals against Final, 6 s windows, 4 s hop) puts the cuts at 2-17 s each, about one per 10-30 s in dense stretches. Jenny's feed was checked only through the 3-feed sum; inter-feed sync was verified only at the start.

Consequence: a clip cannot be cut from the locals with one offset. Offsets measured at the chosen clips (Final seconds : local-Final offset in s):
- A 581: 59.29, 597: 61.29, 629: 62.52
- B 1183: 136.72, 1187: 137.22
- C 2513: 307.42, 2529: 308.79
- D 1792: 202.95, 1804: 219.82, 1832: 222.12
- E 1855: 222.12, 1859: 228.92, 1887: 231.62, 1903: 232.72
- F 772: 87.25, 780: 88.49
- G 2934-2988: 351.85, constant, so this is the one clean case
- H 1533: 166.22, 1549: 167.56, 1561: 168.72

Cut positions are known only to +-4 s; finer detection (shorter window, 1 s hop) is needed before an EDL. The helper `/private/tmp/claude-501/s/030431507006/scratchpad/viral/align.py START END ...` prints the offsets; it reads `*.f32` 8 kHz mono dumps in the same folder (all three locals plus final.f32).

## 2. Framing (frame at t=600 s of each feed, 1280x720)
- Chad: head centered at about x=570. Headphones, boom mic on the left, cluttered attic behind, 3/4 shoulders. A 405-px-wide 9:16 crop centered on x=570 keeps the head and mic arm out. The loft is busy and bright.
- Jenny: centered at about x=640, a Blue Yeti mic covers her chest, blurred virtual background. A 9:16 crop is easy.
- Steve: centered at about x=650, headphones, mic at chin, blurred background. A 9:16 crop is easy.
- No StreamYard overlay, banner or name tag in any local feed. The name tags ("Chad Tindel", etc.), the blue frame, "@softwareinblue" and the URL are baked into the Final grid only. The locals are clean.
- Caveat: Jenny and Steve have heavy background blur with edge ghosting around the shoulders.

## 3. DaVinci Resolve (read only)
- Studio 21.2.1 is running. The current project is `SIB_E47_new`, with one timeline ("Timeline 1", 24 fps, 1920x1080). Its media pool holds only SIB_E47.mov and the E47 wavs.
- The project database lists `SIB_E46` (also E42-E45, E47, others). There is no `SIB_E46_new`.
- I did NOT open SIB_E46, because loading it switches the user's current project. So its timelines and media pool were not inspected, and I do not know whether the local feeds are imported there.

## 4. Transcript
`/private/tmp/claude-501/s/030431507006/scratchpad/e46_transcript.txt` (mm:ss only, no ms). Transcript timestamps match the Final timeline. SPEAKER_00 = Jenny, 01 = Steve, 02 = Chad.
Gaps: the text is missing at about 3:57-4:27, 18:47-19:17, 41:04-41:35 and 54:53-55:10. Whisper loops were present at 5:23, 16:18 and 43:59.
The existing clip YAML is empty (`clips: []`), so there was nothing to contrast against. Millisecond precision is not available; timestamps below are whole seconds written as .000. Snap to word times before cutting.

## 5. Ranked viral picks (Final timeline)
Quoted hooks are verbatim, line breaks removed.

**1. A, "$250 and a prison ID", score 9.** 00:09:41.000-00:09:47.000, then 00:10:04.000-00:10:42.000 (jump cut over the Jim Hooker detour). Jenny only; Steve "That's incredible" 10:42 is optional.
Hook: "Because the Department of Corrections kicks you out of there with a $250 check and a prison ID and says, have a good day."
Travels: shocking stat, ends on a number.
Beats: 09:41 $250 check and prison ID; 10:04 "Most people that go to prison are coming out at some point"; 10:13 kicked out with only the clothes on your back; 10:28 "massive impact"; 10:33 national 45-60%; 10:38 "less than 6% chance of returning to prison".

**2. B, "Julie is an inmate", score 9.** 00:19:43.000-00:20:27.000. Jenny only.
Hook: "Most of the time when they find out, they're shocked."
Travels: clean story payoff.
Beats: 19:45 took a client to the Indiana call center; 19:55 "why is Julie not coming to dinner with us?"; 20:00 Julie runs her program; 20:08 "She's incarcerated."; 20:09 "wait, what?"; 20:12 "cool mic drop moment".

**3. C, "Where is [name redacted]?", score 9.** 00:41:53.000-00:42:45.000. Jenny only.
Hook: "I have a friend who, it's so funny, she was supporting one of our clients and she was killing it."
Travels: award for someone who cannot attend. Name spelling uncertain.
Beats: 41:54 friend killing it; 42:01 president's club plaque; 42:09 "She's incarcerated. She can't go."; 42:13 "where is [name redacted]?"; 42:20 "She's a Talaverde employee" (transcript spelling); 42:27 "wait, what?"; 42:44 "It works."

**4. D, "AI SDRs are not worth it", score 8.5.** 00:29:52.000-00:30:41.000. Jenny, Chad 29:59-30:04, then Jenny; cold-open on the swearing line.
Hook: "I don't think that they're worth a shit today." (profanity, so flag for the platform)
Travels: blunt contrarian take.
Beats: 29:52 "Do I think AISDRs are real today?"; 29:57 worth a shit; 29:59 Chad "absolute garbage"; 30:04 "I don't want to be sold to by a bot"; 30:13 complex B2B conversation; 30:33 "how could you possibly understand how to solve the problem that I'm having being a bot?"

**5. E, "Human quality at AI prices", score 8.** 00:30:55.000-00:31:50.000. Jenny only.
Hook: "It's all day long rejection." (opening line: "I just don't see it as possible because the SDR job,")
Travels: relatable grind, quotable line.
Beats: 30:59 hardest job in sales; 31:02 all day long rejection; 31:10 beaten down for seven hours; 31:14 "let a bot do it"; 31:19 wonder why meetings dried up; 31:35 nobody wants to spend the money; 31:41 "human SDR quality leads at AI prices".

**6. F, "You were wearing orange", score 8.5.** 00:12:52.000-00:13:31.000. Jenny only; there is a transcript dropout at 13:22.
Hook (best line, 13:01): "wait, you sat here, you were wearing orange, you started right here in this new hire class." Opening line: "So during new hire, women that have spent time where we were sitting will come in and share their story and share their career trajectory."
Beats: 12:52 alumni return to speak; 13:01 "you sat here, you were wearing orange"; 13:06 now on the executive team; 13:17 the daydreams while incarcerated; 13:23 no clue how to get there; 13:25 "Televerti shows you that there's a way".

**7. G, "It was magic", score 8.5.** 00:48:54.000-00:49:48.000. Jenny; Steve backchannels only. Cut-free in the Final, so it needs no offset map.
Hook: "Like I daydream very vividly, very detailed scenarios that I'm like, yes, that's going to happen."
Beats: 48:54 daydreams; 49:08 remembers sitting there as a new hire; 49:18 "I want to do that so bad"; 49:35 "big eyes full of wonder and hope and dreams"; 49:41 "I'm telling them what's possible and it was magic"; 49:45 "one of the greatest moments of my life".

**8. H, "A for-profit business", score 8.** 00:25:29.000-00:26:07.000. Jenny, Chad's question 25:52-25:58, Jenny.
Hook: "No matter how you slice it, the prison system in the United States is a for-profit business."
Travels: contrarian claim; overlaps the 6% stat of clip 1.
Beats: 25:29 recidivism and rehab; 25:41 "it's a for-profit business"; 25:47 "why improve it to make less people go to prison?"; 25:52 Chad "is there any data"; 25:58 "Tons of data"; 26:02 "less than 6% chance of returning to prison".

