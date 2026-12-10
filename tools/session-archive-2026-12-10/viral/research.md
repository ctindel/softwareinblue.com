# Viral podcast clips: research (2026-12-09)

Almost every source is a vendor or agency blog; numbers are mostly unsourced. [WEAK] = single-source or unsourced; [CONFLICT] = sources disagree. Sources 1-6 read in full; others are search summaries.

## Sources
1. https://quickreel.io/blog/clip-hook-length-data (2026-07-08) - Scroll-stopper at 1.5-3 s, hook resolved by ~6 s; retains third-party figures (OpusClip: 50-60% of drop-off in first 3 s) and flags several viral stats as unsourced.
2. https://www.kometmedia.com/blogs/podcast-clip-examples-that-drove-reach (undated, 2026) - Contrarian takes, surprising data and named outcomes make clips; most clips start 15-20 s too late; mostly anecdotal, a service pitch.
3. https://dev.to/agentworkshop/how-to-write-a-hook-for-a-podcast-clip-2026-pull-it-from-the-transcript-stay-inside-the-1amh (Nov 2026) - Drop the host question, start on the guest's first strong word; method only, no data.
4. https://www.opus.pro/blog/linkedin-video-caption-subtitle-best-practices (2025-11-11) - Burned-in captions, max 42 chars per line, 1-2 lines, lower third above UI buttons, 2-4 s per caption.
5. https://www.compledio.com/blog/podcast-broll-reference-images-style-lock (2026-08-11) - Attach a style reference image so every generated visual keeps the same look.
6. https://github.com/iart-ai/b-roll-skills (undated, small repo) - Rhythm rules for B-roll on talking heads; exports transparent VP9 or ProRes 4444 overlays.
7. https://www.conbersa.ai/learn/podcast-multi-camera-clip-strategy (2026) - Claims a shot change every 3-7 s; multicam edit first.
8. https://blog.hootsuite.com/social-media-algorithm/ and https://nealschaffer.com/social-media-algorithm/ (2026) - Completion and watch time lead; saves, shares, sends outweigh likes.
9. https://kreateflo.com/blog/can-word-by-word-caption-animation-keep-viewers-hooked and https://rendercut.io/best-caption-styles-retention-engagement (2026) - Word-by-word, 1-3 words on screen, keyword highlight; single-creator test only.
10. https://developers.openai.com/cookbook/examples/multimodal/image-gen-models-prompting-guide (official) - Image prompting guide; check transparency support.
11. https://www.clipspeed.ai/blog/linkedin-video-clips-b2b-leads.html (2026) - B2B: cold open, contrarian hook, avoid inflated claims.
12. https://syncstudio.ai/blog/short-form-video-mistakes (2026) - Slow intros, foreign watermarks.

## 1. Moment selection
- Clippable beats: a contrarian claim, a specific number, a strong opinion, a story turn, a named outcome (sources 2, 3, 11). Summary or recap segments do not clip well (2).
- Start at the payoff, not the setup. Conversation rarely opens on its strongest line; trim 15-20 s of lead-in (1, 2) [WEAK: anecdotal].
- Host question: the only guidance is to cut it and carry the question as on-screen text, starting on the guest's first strong word (3). No data tests this [WEAK]. Keep it only if short and itself the hook.
- Cold open: all sources agree; open mid-thought, put any needed context in the text hook.
- Arc: claim, evidence or story, consequence; end on the consequence in the last ~3 s (2, 3).
- Loop endings: no source gives data. Treat as untested [WEAK]. A last line that echoes the hook is cheap to try.
- Length [CONFLICT]: Shorts 30-33 s peak (2); Reels 30-45 s (search summary); generic 20-60 s; LinkedIn quoted as 30-90 s, with another claim of 60-90 s best and under 30 s underperforming. Nobody offers a controlled study. Our 30-75 s range fits Shorts and LinkedIn; test the 30-45 s versus 60-75 s split on LinkedIn.
- Retention bands: 70-90% viewed versus swiped called best; under 60% rarely performs (1) [WEAK].

## 2. Edit style
- First 1-3 s: a plan of text hook at 0-1 s, guest's first strong word at 1-2 s, explanation at 2-3 s (3). The clip must work muted (4). Slow intro, greeting or logo sting is the top-cited killer (12).
- Captions: burned in, bold sans-serif, white or yellow with dark stroke, contrast at least 4.5:1 (4). Word-by-word with 1-3 words visible and one highlighted keyword is the dominant recommendation (9). The evidence is one creator's 40-Short test (48% to 79% average viewed) and untraceable "millions of clips" claims [WEAK]. Keep captions in the lower-middle zone clear of platform buttons (4); no source gives pixel safe zones [WEAK]. Highlight color must differ from the background (9).
- Cut cadence: claims of a shot change every 3-7 s, cuts under 3 s look chaotic, and static holds beyond 7 s cost 10-25% retention (7) [WEAK: no method shown]. Remove dead air with jump cuts; do not add cuts for their own sake.
- Speaker switching: cut to whoever talks, all cameras at the same frames (7). Use a face-tracked 9:16 crop per feed; a fixed center crop loses the speaker (7).
- Zooms or punch-ins: no data found; use slight scale changes at emphasis words [WEAK].
- B-roll cadence: the one concrete rulebook (6): keep the speaker alone at most ~8 s; overlay graphics 3-8 s; no back-to-back full-frame graphics; open and close full-frame graphics on the speaker; visuals lead speech by ~6 frames. A "change visuals every 2-4 s" figure was not substantiated.
- Sound design, progress bars, end cards, named top B2B creators: no evidence found; not claimed.

## 3. Platform signals (2026)
- All platforms: completion, average percentage viewed and rewatches lead; shares, sends and saves outweigh likes (8). Weights are unpublished.
- Reels: Mosseri named watch time, likes, sends per reach (via 8); sends said to weigh most for non-followers [CONFLICT on ordering]; saves matter for Explore.
- YouTube Shorts: viewer satisfaction proxy; average percentage viewed and swipe-away rate decide push beyond subscribers (8). Loops that inflate percentage viewed: untested [WEAK].
- TikTok: completion and rewatch rate. The "70%+ watch-through to amplify" threshold appears only in vendor content [WEAK].
- LinkedIn: dwell time and quality comments; reply within the first hour; native upload beats links (~52% longer view, single vendor) [WEAK]; reactions weak [CONFLICT].
- Posting copy: no tested rules; common advice is hook in the first line, a specific question for LinkedIn comments, copy native per platform [WEAK].

## 4. AI visuals as overlay or B-roll
- Style lock: use one reference image or one fixed style block repeated verbatim in every prompt, changing only the subject (5, 10). State palette, stroke width, corner style and padding explicitly.
- Transparent overlays: prompt a single isolated sticker-style subject, flat vector, bold flat colors, thick white die-cut border, no shadow, no background objects, no text, centered with margin. Avoid the words "transparent backdrop" and "grid pattern", which can draw a fake checkerboard (search summary of several guides). Flat art is easier to cut out than photoreal.
- [CONFLICT] Transparent output support differs by model and API version; one source says it was removed in Sept 2026. Verify in OpenAI docs (10). Fallback: generate on flat solid color and remove the background in the editor or with a keyer.
- Treatment: small overlay beside the speaker and off the face (default), full-frame cover only 3-8 s (6). Visuals illustrate the speaker's literal words and numbers; do not invent facts (6).
- Motion: no source tested Ken Burns, pop-in or wiggle. Default guess: 100-108% slow scale, 6-10 frame pop-in, wiggle only on emphasis [WEAK].
- Avoid: random AI people unlike the guest (5), mismatched styles, text inside generated images, stock-like full-frame imagery.

## 5. Anti-patterns
- Slow intro, greeting, logo animation (12).
- Visible foreign-app watermark: widely stated to cut reach; a "60-80% drop" is unsourced [WEAK]. Hootsuite only says visibly recycled video may be shown to fewer people. Export clean.
- Small or low-contrast captions, captions in the button zone (4, 9).
- Starting with the host question or "earlier we talked about" context (3, 11).
- Clips that start 15-20 s late (1, 2); static center crop or letterboxed wide shot (7).
- Over-cutting under 3 s (7) [WEAK]; inflated B2B claims (11); identical copy on every platform (12).

## Checklist for a viral podcast clip
1. Pick a moment with one claim, number, opinion or story turn; skip recaps.
2. Start on the guest's first strong word; cut the host question or turn it into on-screen text of at most ~8 words.
3. First line visible by 0-1 s; scroll-stopper by 3 s; hook resolved by ~6 s.
4. Total length 30-45 s default; 60-75 s only if the arc needs it (conflicting evidence; A/B test).
5. Open mid-thought.
6. Last 3 s carry the consequence or punchline; end without an outro.
7. Burn in captions, 1-3 words at a time, keyword highlighted, bold sans-serif, white or yellow with dark stroke.
8. Contrast at least 4.5:1; highlight color unlike the background.
9. Captions in the lower third, above platform buttons.
10. Max 42 characters per caption line, 2 lines.
11. Face-tracked 9:16 crop per camera feed, speaker's face in the upper-middle; never a fixed center crop.
12. Switch camera to the active speaker; cut all feeds at the same frames.
13. Remove dead air and filler with jump cuts; no shot held static longer than ~7 s without a visual change (weak evidence).
14. Speaker alone at most ~8 s before a graphic or zoom.
15. Overlay graphics beside the speaker, off the face; 3-8 s each.
16. Full-frame graphics open and close on the speaker.
17. One locked style block in every image prompt; only the subject changes.
18. Overlays: flat vector sticker, white die-cut border, no text, no shadow, transparent PNG (verify model support).
19. Export clean: no foreign watermark; platform-native copy per platform; hook in first line.
20. Measure per platform: average percentage viewed, swipe-away, shares, saves or sends; aim for 70%+ viewed (vendor figure) and tune from your own data.
