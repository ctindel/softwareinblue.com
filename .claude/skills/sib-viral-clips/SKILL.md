---
name: sib-viral-clips
description: Use when making a viral clip from a finished SIB episode, exported in both 16:9 and 9:16: finding moments, planning shots and illustrations, assembling in DaVinci Resolve with word-highlighted captions, and delivering a draft for owner review.
---

# sib-viral-clips

Turns a finished "Can I get that software in blue?" episode into clips, always exported in both 16:9 and 9:16, with a text hook, active-speaker switching, illustration overlays and word-by-word karaoke captions. Rules live in `references/virality-table.md` (IDs V-01 and up); this skill cites them by ID and does not copy them. Rules change through `sib-viral-trends`. Copy for the post itself: `sib-social`.

Every clip is exported in **both** aspect ratios from the same timeline and edit (see Brand frame and section g). Output goes to the episode folder `~/Documents/Business/Software_in_Blue/Episode<N>/` (section g) and stays a draft until the owner approves it. Never publish, schedule or post anything.

## Disk rule

Disk is tight. Never copy the source video. Reference sources in place. Write intermediates (cut audio, frames) to a scratch folder and delete them when the clip is done. Keep only the final render, the clip log and the **cutaway art, which is never scratch** (see "Cutaway art is permanent" below).

## Cutaway art is permanent

Owner rule: **the cutaway art is always saved so clips can be re-rendered in the future.** Ep 46 lost 146 cutaway PNGs that sat in a deleted scratchpad, and its clip timelines now render black. Cutaway art is re-render source material, not temp work, so it is keep-forever content: it belongs in `Documents/Business/Software_in_Blue` under the archive-folder rule (that folder is for keep-forever files only), and the disk rule's scratch cleanup never applies to it.

1. **Location.** Write every cutaway image (generated, keyed, exported from Fusion, or sourced) directly to `~/Documents/Business/Software_in_Blue/Episode<N>/editor/source/cutaways/c<clip>/` (`<clip>` is the clip number). It is a subfolder of the episode's source directory, next to `quicktime/` and `streamyard/`. Never write it to `/tmp`, a scratchpad, `/var/folders` or any session-specific path, even "for now", and never copy it there from somewhere else later: a path that is not the final path is how the art gets lost.
2. **Manifest.** Keep `Episode<N>/editor/source/cutaways/cutaways-manifest.csv` current as files are added, with columns `clip,file,start_s,end_s,sha256,size,how_produced,prompt_or_source`. `file` is relative to the cutaways folder (`c1/cut_C1_03.png`); `start_s` and `end_s` are the cutaway's start and end in the clip; `how_produced` is `generated`, `keyed`, `fusion-export` or `sourced`; `prompt_or_source` is the image prompt (generated) or the origin URL or file (sourced). **The manifest is add-only too:** a manifest that changes is saved under a dated name next to the old one (`cutaways-manifest.<YYYYMMDD>.csv`, or `-<HHMM>` / `-<N>` when it changes again the same day), never overwritten. The **newest copy is the manifest**: the plain name counts as the oldest, dated names order by date, then by the `-<HHMM>`/`-<N>` suffix as a number. The done-check reads only the newest copy and fails if it lacks the required columns; keep the newest copy complete, because older copies are history and are not consulted.
3. **Loaders.** Every Fusion Loader and every media-pool image in the clip timelines references the archive path above, never a copy. Import and wire the art only after it is in the archive folder.
4. **NAS and Drive sync (required step, before the clip build is done).** Add-only: never overwrite, never delete, never change Drive sharing (copies stay private). A changed file gets a new name, not an overwrite.
   - NAS (`/Volumes/Public/Backup/Chad/Business/Software_in_Blue/Episode<N>/editor/source/cutaways/`): `rsync -a --ignore-existing --exclude cutaways-manifest.csv ~/Documents/Business/Software_in_Blue/Episode<N>/editor/source/cutaways/ /Volumes/Public/Backup/Chad/Business/Software_in_Blue/Episode<N>/editor/source/cutaways/`. No `--delete`. `--ignore-existing` never overwrites, so the manifest is refreshed by hand under a dated name: if the NAS copy of `cutaways-manifest.csv` is missing, copy it as is; if it differs from the archive's, copy the archive's next to it as `cutaways-manifest.<YYYYMMDD>.csv` (`cp -n`); if that dated name already exists from earlier the same day (`cp -n` would skip it), use `cutaways-manifest.<YYYYMMDD>-<HHMM>.csv` or a `-2` counter instead.
   - Drive (`Software_in_Blue/Episode<N>/editor/source/cutaways/`, same layout, owner's Elastic account like earlier clip syncs). `gws` takes `--upload` only for a file inside its working directory, so `cd` to the file's folder and pass `./name`. Create a missing folder, then upload, one file at a time, only after listing the target folder shows the name is absent (otherwise skip it, or upload under a new name):
     ```
     export GOOGLE_WORKSPACE_CLI_CONFIG_DIR=~/.config/gws-elastic-ctindel
     gws drive files list --params '{"q":"'\''<PARENT_ID>'\'' in parents and trashed=false","fields":"files(id,name,size,md5Checksum)"}'
     gws drive files create --json '{"name":"c1","mimeType":"application/vnd.google-apps.folder","parents":["<PARENT_ID>"]}' --params '{"fields":"id"}'
     cd ~/Documents/Business/Software_in_Blue/Episode<N>/editor/source/cutaways/c1
     gws drive files create --json '{"name":"cut_C1_03.png","parents":["<C1_FOLDER_ID>"]}' --upload ./cut_C1_03.png --upload-content-type image/png --params '{"fields":"id,name,size,md5Checksum"}'
     ```
     Only `files list` and `files create` are allowed here: never `files update`, `delete`, `trash`, `emptyTrash`, or any `permissions` command, and do not use `podcast_lib.asset_sync` for this (it updates changed files in place). The manifest goes up as a `cutaways-manifest.<YYYYMMDD>.csv` copy when Drive's differs (make the dated copy in a temp folder, upload from there).
   - Verify by sha256 (NAS) and by size plus md5 (Drive), not by "the command exited 0". If the NAS is not mounted, say so and leave the step open; do not call the build done.
5. **Done-check (before declaring a clip build done, with section f).** Export the Loader paths with `scripts/resolve_loader_paths.py`: copy it, set its two constants `EXPECTED_PROJECT` (exact project name, e.g. `SIB_E49`) and `EPISODE` (int) at the top, and run the copy through `run_script`, passing the edited file's full text as the `script` argument (no argv exists there, so the constants are the guard). Per the tool description the sandbox has no `sys` or `os`, `resolve` is pre-injected, and the value of the variable `result` is what comes back (print is captured too). The script therefore sets `result` to the list of `{"timeline", "path"}` dicts, or to `{"error": "REFUSED: ..."}` on a refusal (it never calls `sys.exit`); if `result` is a dict with `error`, stop and fix the constants or the open project. **Before relying on it, do ONE safe trial run in a non-owner project** (a throwaway project you created, never `SIB_E49` or any project the owner has open) with the constants set to that project's name, and confirm that `result` and the printed JSON come back as described and that a deliberately wrong `EXPECTED_PROJECT` returns the `REFUSED` error value; record the outcome in the clip log. It refuses, reading nothing, if a constant is still the placeholder, no project is open, or the open project's name is not exactly `EXPECTED_PROJECT`; it never guesses the episode, and it only calls Resolve `Get*` methods. Do not point it at a project the owner is working in. Save its `result` as `loaders.json` and run `python3 -m scripts.podcast_lib.cutaway_check --episode <N> --loaders loaders.json`. Exit 0 means every Loader path is a real file under the archive cutaways folder, listed in the manifest with matching sha256, size and `c<clip>` folder, and present with the same hash on the NAS; the archive's NEWEST manifest copy (see Manifest above; a dated copy beats an older plain-name one) must also be on the NAS with the same hash, under the plain name or a `cutaways-manifest.<YYYYMMDD>.csv` name (when the manifest changed twice in one day, add a time or counter to the dated name: `cutaways-manifest.<YYYYMMDD>-<HHMM>.csv` or `cutaways-manifest.<YYYYMMDD>-2.csv`; the check accepts both). Exit 1 lists problems (any `/tmp`, scratchpad or other outside path, a missing file, a missing, unreadable, non-UTF-8, malformed or stale manifest, an unreadable loader file, an empty path list). Exit 2 is bad input (malformed `loaders.json`, a null byte, a symlinked cutaways folder or a symlinked archive manifest); the checker never prints a traceback. The manifest is read-only hashed and must be a real file: a symlinked archive manifest is refused (exit 2) and a symlinked NAS or Drive manifest copy does not count as a copy. The Drive copy and Drive manifest are checked too when `--drive-root` points at a Drive for desktop mount of `Software_in_Blue`; without a mount, check Drive by listing `Episode<N>/editor/source/cutaways` with `gws` and comparing names, sizes and md5 to the manifest, and record the result in the clip log.

## Brand frame

Every clip, both ratios, carries the same frame. Derived from the owner's Episode 45 clips (one 16:9 and one 9:16 frame of the owner's Ep 45 clip 1; ask the owner for them, they are not kept in the repo); the owner asked to keep their information, not copy them exactly. Positions are fractions of frame width (x) and height (y), measured from the top left.

Shared elements, visible for the whole clip until the end card (V-43):

- **Background:** solid cornflower blue `#6495ED`.
- **Handle `@softwareinblue`:** black text (as in the Ep 45 reference) in the same condensed display font, centered horizontally and vertically centered in the blue band between the top of the frame and the top edge of the video rectangle (V: band Y 0 to 270, center Y 135, y 0.0703; H: band Y 0 to 112, center Y 56, y 0.052), height about 0.05 of frame height, so equal blue above and below it; it never touches the video edge. Always visible, never covered by overlays.
- **Speaker video:** a framed rectangle on the blue, from the active speaker's feed (switches per V-14).
- **Speaker-name tab (owner rule, replaces the Ep 45 reference style):** the speaker's name (guest or host, e.g. "Chad Tindel") in the Futurama font, white, on a cornflower-blue `#6495ED` box laid over the lower-left corner of that speaker's video, **flush along the bottom border of the video: its bottom edge touches the video's bottom edge (owner rule), it does not float inside the video**. **The box has no white outline, border, stroke or shadow: it is a solid `#6495ED` fill with exactly the same RGB as the blue background under the video, so the seam between the box and the blue band below the video is invisible and the tab reads as part of that band.** Only the name text (white Futurama) is drawn on it. Same tab for hosts and guests; it follows the active speaker. Font files: `design/fonts/Futurama-*.ttf` in the repo (Bold or SemiBold for legibility), the original font files are in the owner's Futurama font folder (ask the owner; the repo copies are enough to build). The box sits on the video's left edge and bottom edge (touching both). **It is sized from the measured text, not a fixed box:** measure the name's rendered width and height in Futurama at the chosen size (Text+ bounding box or a font-metrics call), then box width = text width + 2 x padding and box height = text height + 2 x padding, padding about 0.012 of frame height (at least 0.01), so the name always fits inside with margin. The widths in the tables below are examples for "Chad Tindel" only. Test with a long name (for example a 20+ character guest name such as "Christopher Montgomery-Smith") and confirm it still fits and the box stays inside the video. Font size is about 1.4x the Ep 45 reference (owner): text height (ascender to baseline) about 0.06 of frame height in 16:9 and about 0.043 in 9:16 (reference measured about 0.044 and 0.031; estimates from the frames, check visually in the first build and adjust to keep the 1.4x). White on `#6495ED` is about 3:1, under V-10's 4.5:1 caption rule; a name tab is not a caption, but use the Bold weight at a size readable on a phone (see open question 1).
- **Nothing may overlap or cover the name (owner rule, V-41, V-42).** The **captions sit entirely above the name tab's top edge with a safety margin of at least 24 px, for the whole clip, on both ratios**. **Worst-case tab policy (v8, replaces the earlier two-line reserve): the tab keeps its height and shrinks the font to fit a single line** (maximum text width 640 px on 9:16 and 700 px on 16:9, minimum font 38 px on 9:16 and 41 px on 16:9), so the tab's top edge never moves and the captions never need to move for a long name. If a name does not fit on one line at the minimum font, stop and ask the owner (shorten the displayed name, or allow a two-line tab, which then needs a taller reserved zone). The hook card, cutaway words and any end card stay out of the tab's box too, and nothing is drawn above the tab layer, so the tab's pixels are always intact. The tab track is the top video track.
- **Hook card must never overlap the name tab.** The y ranges below are disjoint, with at least 24 px of gap between the card's bottom edge and the tab's top edge; if a longer name makes the tab taller or wider into the card, shrink or move the card up, never the other way around.
- **Hook card (owner, V-38, V-39):** white box, black bold text in **two bold lines on 9:16 (one or two on 16:9; the built 16:9 card is one line)**, one phrase in red (`#E8290B` or similar), at most 8 words (V-03). **The text is large and the white box hugs it** (owner rule, V-39): padding about 24 px horizontal by 14 px vertical, rounded corners, sized from the measured text width and height of the two lines, so the box is only as wide as the longer line plus padding. It **never spans the video edge to edge in either ratio**: keep at least 60 px of video visible on each side on 9:16 and at least 48 px on 16:9; the built 9:16 card is centered on x 540 and reaches x 150 to 930, wider than the caption cap (see open question 4). Choose the type size so the hugging box usually reaches about 70 to 85% of the video width (this replaces the earlier "at least 75% of the video width" box rule, which conflicted with a hugging box). **It is on the very first frame (frame 0) at full size and full opacity**, so the still or thumbnail shows it: the entrance animation must never start from empty (no fade-in, scale-up or slide-in that leaves frame 0 without the card); only the exit is animated. It **holds until about 7-8 s (past the first sentence)**, then fades out. It stays **off the face, the name tab and the caption box** for its whole time on screen. **Frame 0 must also be a good still:** the speaker's eyes open, mouth not mid-blink or mid-word-distortion, no half-written cutaway or transition on it.
- **Captions (owner, V-30, V-37):** word-by-word karaoke (V-10, V-11): white text with a 4-6 px dark stroke at 1080 wide, the spoken word in yellow, 1-3 words at a time (default 3), 2 lines at most, bold sans-serif about 64-72 px at 1080 wide (our choice, no source gives sizes), synced within about 150 ms of the spoken word. **Each caption block sits on a translucent dark-gray rounded backdrop box** so it reads over any footage: default `rgba(30,30,30,0.75)` (0.65 failed the yellow check, see below), padding about 16 px horizontal by 10 px vertical, corner radius about 14 px; the box hugs the caption text and resizes with it (word-to-word the box may stay fixed to the 1-3 word block width to avoid jitter). **Measure the contrast** (see QA): the blended box color is `alpha x 30 + (1 - alpha) x footage`; measured on the Ep 46 clip: alpha 0.65 on a bright frame gave white 4.3:1 and yellow 3.3:1 (fail); alpha 0.75 worst case over pure white gave white 7.3:1 and yellow 5.6:1 (pass). Start at 0.75; raise it (up to about 0.8) if a brighter frame fails, and record the final alpha. Captions go **inside the video rectangle, never in the blue border**, and for 9:16 the caption block's **bottom edge is at or above Y 1248**. **Captions are always horizontally centered on the video rectangle** (owner rule: 9:16 center x 540, 16:9 center x 960; the box center differs from the video center by 2 px or less). On 9:16 the right 192 px stay clear of the platform buttons by capping the box at a maximum width of 696 px (x 192 to 888, centered on 540) and letting longer text wrap to a second line; do not shift the box left to keep clear (the v4 box at x 71 to 873, center 472, was off-center for exactly that reason). On 16:9, captions sit in the lower third of the video rectangle with a 48 px margin to its edges.

**One H number (decision).** The video rectangle for 16:9 is **1520x855** (the size the clip builder actually built), centered in the 1920x1080 frame: x 200 to 1720, y 112 to 967. The earlier figure of about 1421x799 (measured from the Ep 45 reference frame) is dropped. The positions below follow from 1520x855 centered; the vertical placement is derived, so confirm it against the built timeline.

**16:9 (1920x1080):**

| Element | Position (v8 build, Ep 46 clip 1) |
|---|---|
| Handle | centered, vertical center Y 56 (y 0.052, middle of the band above the video) |
| Video rectangle | 1520x855, x 200 to 1720, y 112 to 967 (16:9, wide blue margins) |
| Name tab | flush bottom-left of the video, no outline: x 200 to 601 for "Chad Tindel", y 845 to 975 (130 px tall; its bottom edge runs 8 px past the video bottom into the same-color blue band, which is invisible) |
| Caption box | x 625 to 1295 (center x 960, the video center), y 743 to 820; its bottom edge is 24 px or more above the tab top (845); alpha 0.75 |
| Hook card | x 288 to 1632, y 124 to 248, one line, box hugging the text; frame 0 to about 7.6 s |
| Cutaway art zone | y 175 to 720 (x 230 to 1690); art heights 332 to 448 px (the cost of the caption rule); cutaway words stay in this zone |
| End card | 2.5 s, full frame (1920x1080), `SIB_EndCard_16x9_1920x1080.png`; 0.3 s fade in (V-43) |

**9:16 (1080x1920), built layout.** The video rectangle is **1080x1200 at Y 270 to 1470**, full width. A taller **1080x1350 (4:5) was tested and rejected**: the sharpness test failed (visibly worse, blocky hair and amplified streaks), so 1350 is **not viable with a 1280x720 source** and would need higher-resolution feeds. 1080x1200 is the second fallback tier; the last tier, **1080x1100** (Y 270 to 1370), was not needed. The top band (Y 0 to 270) holds the handle; the **bottom blue band (Y 1470 to 1920, 450 px) stays empty**. The video extends beneath the platform UI zone on purpose. **Captions, the hook card and cutaway words stay at Y 1248 or above; the name tab is the one exception** (owner rule: flush on the video's bottom edge, so it is under the UI zone on 9:16, a known trade-off). Earlier figures (1080x1428, 1080x980, 1080x1350) are dropped. The numbers marked "built" come from the Ep 46 clip 1 build; text widths and card width are examples that change with the name and hook text.

| Element | Position (v8 build, Ep 46 clip 1) |
|---|---|
| Handle | centered in the top band Y 0 to 270, vertical center Y 135 (y 0.0703) |
| Video rectangle | 1080x1200, x 0 to 1, Y 270 to 1470 (y 0.1406 to 0.7656) |
| Name tab | flush bottom-left of the video, no outline: (0, 1326) to (446, 1470) for "Chad Tindel", 144 px tall; below Y 1248 by owner choice |
| Caption box | alpha 0.75, 16x10 padding, radius 14; bottom edge Y 1062 on talking-head parts and Y 1222 during cutaways (top Y 1128 in cutaways); centered on x 540 with a maximum box width of 696 px (x 192 to 888, so the right 192 px stay clear), longer text wraps; always at or above Y 1248 and at least 24 px above the tab top (1326) |
| Hook card | box hugging the text (as built): x 150 to 930, Y 195 to 465 on frame 0, straddling the video's top edge (video top Y 270) and reaching past x 888 and above Y 270, both platform UI zones (open question 4); frame 0 to about 7.6 s (frames 0 to 228) |
| Cutaway art zone | Y 330 to 1070 (x 30 to 1050); art heights about 414 to 640 px, minimum top margin 97 px; cutaway words at Y 1248 or above |
| Bottom band | Y 1470 to 1920: empty |
| End card | 2.5 s, full frame (1080x1920), `SIB_EndCard_9x16_1080x1920.png`; 0.3 s fade in (V-43) |

**Source crop (9:16), built.** The feeds are 1280x720. Crop the feed to about **648x720** (face-tracked, V-13) and scale about **1.67** to 1080x1200. Run the **sharpness test** again on each new source: the test at 4:5 (crop about 576x720, scale 1.875) failed on the Ep 46 feed; if 1080x1200 also looks soft on another feed, fall back to **1080x1100** (crop about 706x720, scale about 1.53), and use 1080x1350 only with higher-resolution feeds. Record the tier used in the clip log. The 16:9 rectangle also upscales the feed (1520 / 1280 = 1.19).

**9:16 safe zones (V-30).** From the ad-format specs, platform UI covers roughly the top 270-290 px, the bottom 672 px (so Y 1248 is the last safe row) and the right 192 px on Shorts and TikTok; a conservative core is X 60-888 (right 192 px clear), Y 270-1248. These are ad specs, not organic specs and vary by device; test on a real phone. The video rectangle extends below Y 1248, but text and brand items stay inside the core (X 60-888 for general text; captions are centered and capped at x 192-888) with these known exceptions: the handle (open question 2), the name tab (open question 3) and, as built, the hook card (open question 4). Cutaway art may fill the whole video rectangle (images, not text); cutaway words stay at Y 1248 or above.

**Open questions for the owner** (provisional defaults are marked and stay until you answer):

1. **Name tab contrast.** Captions now sit on the 0.75 dark backdrop box (V-37), whose contrast is measured. The remaining question is the name tab: white on `#6495ED` is about 3:1, under 4.5:1. Provisional: keep it (the owner chose the colors); use the Bold weight at a phone-readable size. OK?
2. **Handle in the top UI zone (9:16).** The handle (center Y 135) sits in the top 270 px that platform UI can cover, as in the Ep 45 reference. Provisional: keep it centered in the top band. Accept?
3. **Name tab under the UI zone (9:16, owner-chosen).** The name tab is flush on the video's bottom edge (Y 1326-1470), below Y 1248, so Shorts and TikTok UI can cover it. Decision recorded as a known trade-off; captions, hook card and cutaway words stay at Y 1248 or above and the caption box stays clear of the tab. Revisit if clips show the tab hidden on a real phone.
4. **Hook card in platform UI zones (as built).** The built 9:16 card (x 150-930, Y 195-465) straddles the video top edge: its top is in the top UI zone (above Y 270) and its right edge passes x 888, where platform buttons sit. The built 16:9 card is x 288-1632, y 124-248, one line. Provisional: as built. Accept, or narrow it to x 60-888 and Y 270 or below? It must stay off the face (frame grabs at 0 s, 3 s and 7 s) and holds frame 0 to about 7-8 s (V-39).

## Quote gate (before the clip is built)

Pick and record the quote **before** building the clip: `clips[].overlay_text` (at most 45 characters) and, when you have one, `clips[].overlay_highlight` (a verbatim phrase of it, at most 6 words; checked only if present) in `episodes/Episode<N>/SIB_E<N>_metadata.yaml`, and render both cards under `hugosite/static/img/episode/Episode<N>/Clip<K>/d2/` (`short-tiktok-1080x1920-blue.png`, `thumbnail-youtube-1920x1080-blue.png`). The hook card burned into the video uses this same quote. `scripts/podcast_lib/clip_quote_gate.py` enforces it: `clip_manifest build/publish`, `schedule-clips`, `upload-clip`, `publish-clip-socials`, `publish-clip-youtube` and `top-up-clip-socials` refuse a clip that lacks any piece and name what is missing. Only `clip_manifest`, `schedule-clips` and `upload-clip` take `--allow-missing-quote` (a deliberate legacy bypass that still lists the clips); the publish commands have none. Legacy clips with no quote, an over-long quote or no cards are refused until backfilled.

## a. Inputs

- Finished episode mp4 (Final timeline render).
- Transcript with word-level timestamps (`sib-transcribe`).
- Individual StreamYard local feeds in the episode's `editor/source/streamyard/local` folder.
- Per-person offset from each feed to the Final timeline. Find it by audio cross-correlation with the Final mix and verify by checking a clap or word at two points; record offsets in the clip log. If a feed cannot be aligned, say so and stop.

## b. Moment finding

Rank by the selection rules: V-01 (one claim, number, opinion or story turn), V-02 (start at the payoff), V-04 (cold open), V-06 (self-contained arc ending on the consequence), V-08 (length). Favor a question-then-answer or a solo statement.

- Hook quotes are **verbatim** from the transcript. Never paraphrase. Score each candidate quote with section b2 ("What makes a quote viral").
- Per V-03, drop the host question or turn it into on-screen text of at most 8 words.
- List 5-8 candidates, each: start-end timestamps, speaker sequence, hook line, one-line arc, score with reasons (which V-rules it meets), length.
- **Ask the owner to pick** before spending time on shots or art.

## b2. What makes a quote viral

Use this to pick the quote on a clip thumbnail card (and the on-screen hook line) and to rank candidate moments. The numeric thresholds below (20-35 and 45 characters, 5 of 8, the 5-10 second payoff window) are SIB synthesis, unvalidated: no source measured them for quote cards. Evidence behind the rest is mostly vendor analyses and practitioner experience, a little platform data; treat it as odds, not guarantees. Details and sources: `docs/viral-quote-research.md`.

### Scoring checklist (1 point each; pick the highest, never ship below 5 of 8; the 5 of 8 threshold is SIB synthesis, unvalidated)

1. **Hook type.** The quote is one of: contrarian or counterintuitive claim ("Nobody really wants to hear buzzwords"); specific number, name or concrete story detail ("$2.5M and six people is enough"); confession or vulnerable admission ("I had zero respect for sales"); blunt verdict or emotion ("AI prospecting emails are just gross"); a warning or identity call aimed at "you" (the viewer's role, the viewer's risk). Open-loop teasers ("here is what changed") only if the clip pays off. Flat explanation ("Training is a very strategic company function") and setup score 0.
2. **Length.** Target about 6 words, 20-35 characters (SIB synthesis, unvalidated). Hard maximum for the card: 45 characters (SIB synthesis, unvalidated; the 6-word hard cap applies to the highlight only). (The validator's 90 characters is an outer limit for the model, not a target; a 46-90 character quote may pass validation but should not be picked for the card unless nothing shorter works.)
3. **One claim.** One idea, one verb. No "and ... but ..." chains.
4. **Self-contained test.** Read it alone, as a stranger on a feed. No dangling "it / they / he / that" pointing at an earlier sentence, no unexplained acronym or product name, no "as I said". If the first sentence needs the previous one, drop it.
5. **Payoff test.** The clip must deliver what the quote promises within its first 5-10 seconds of speech (SIB synthesis, unvalidated), and the claim must be true to what the guest argues. Bait that the clip does not pay off costs the swipe-away rate and trust.
6. **Complete thought.** Starts at a natural beginning and ends on the payoff word. Never a mid-thought fragment ("The amount of time it takes to organize an event").
7. **Plain words.** A buyer or engineer outside the guest's niche understands every word. Jargon only if it is the surprise itself.
8. **Highlight words.** See below.

### Highlight rules (the `highlight` field, verbatim, at most 6 words)

- Highlight the 1-3 words that carry the surprise, verdict, number or emotion: "buzzwords", "big and brittle", "no deal", "$2.5M". When the quote is a verdict on a named thing, the 3-word phrase naming it may be highlighted instead ("AI prospecting emails"); the verdict word alone ("gross") would be sharper.
- Never highlight the subject pronoun, a function word, or a bland category word alone ("Training", "Pricing", "signals").
- One highlighted run per card. More than one run dilutes the emphasis.
- The highlight must appear in the quote exactly (same case and punctuation); the validator enforces this.

### Hard rules (SIB)

- The quote is the **guest's own words**, a contiguous excerpt (fillers may be dropped, "..." may join two excerpts of 3+ words with no negation between). Never the host, never paraphrased, never reordered.
- No invented claims: the quote must not say more, or something sharper, than the guest said in context.
- Never the word "elastic" on a card.
- No profanity, no raw URLs or handles.

### Do and don't, from SIB's own clip quotes (plan.csv; Ep41 and Ep42 rows were owner-approved, Ep37-40 came from upload titles, sheet highlights or metadata overlay text)

Do (score high):

| Quote | Highlight | Why it works |
|---|---|---|
| Nobody really wants to hear buzzwords | buzzwords | Contrarian, one claim, 37 chars, highlight is the payload word |
| Salesforce is big and brittle | big and brittle | Blunt verdict about a named thing, 29 chars |
| AI prospecting emails are just gross | AI prospecting emails | Emotion, relevant to the B2B audience; highlight names the target (see highlight rules) |
| No next steps means no deal | no deal | Rule of thumb a "you" can use, 27 chars, payoff is the highlight |
| $2.5M and six people is enough | $2.5M | Specific numbers, surprising scale |
| I had zero respect for sales | zero respect | Confession, personal stakes |

Weaker under this rubric (these Ep41/Ep42 quotes were owner-approved before the rubric existed; keep as warnings):

| Quote | Problem |
|---|---|
| It was two million dollars | No referent: fails the self-contained test, "it" points outside |
| It took a while to convince Eric | Needs the previous context and an unknown name |
| They snuck him in through the gate | Two unresolved pronouns; story setup with no payoff on the card |
| The amount of time it takes to organize an event | Mid-thought fragment, 48 chars (over 45), no claim |
| It's those additional signals that we need to mine | 50 chars, jargon, "those" needs context; highlight "signals" is vague |
| Skywalker was designed to be a modern Abbey Road | 48 chars; a good fact but a long card, shorten ("a modern Abbey Road") |
| Training is a very strategic company function | Flat explanation, no tension; highlight "Training" is a category word |

### Platform notes (for the post, not the card)

Card and first 3 seconds are shared across platforms; adapt the rest. YouTube Shorts: swipe-away is the gate, start on the claim. LinkedIn: professional insight and a clear claim, longer is fine (30-90 s), captions burned in. Instagram Reels: shares and watch time matter, original uploads, keep short. Facebook: older, more skeptical audience, back a bold claim fast with proof, practical value. X: burned-in captions are mandatory (no auto-captions), short.

### Sources

See the 19 sources in `docs/viral-quote-research.md` (QuickReel, OpusClip, Komet Media, Content Allies, Conbersa, Emplifi, Wistia, Hootsuite, Vidyard, Resonate, Parsayla, Shootsta, Wavevision, Dataslayer, Ampifire, Acquisition.com).

## c. Shot plan

A cut list for the chosen moment:

- Start on the guest's strongest word (V-02); remove dead air with jump cuts (V-15).
- Use each speaker's own camera feed, with the per-person offset applied.
- Face-tracked crop per feed, face upper-middle (V-13), done once for the 9:16 video rectangle and once for the 16:9 rectangle (the 16:9 crop can be the full feed). A fixed center crop is not acceptable in 9:16.
- Switch to the active speaker, all feeds cut at the same frames (V-14).
- Hook card on frame 0 at full size and opacity, held to about 7-8 s (V-05, V-38, V-39); choose a start frame that is a good still (eyes open, no mid-blink).
- No shot static over about 7 s and no speaker alone over about 8 s without a visual change (V-15, V-16).

## c2. Filler removal

Owner requirement (V-28): remove as many filler words as possible from each clip. The edited Final mp4 already had fillers cut, but the StreamYard local feeds are raw and still contain them, so do this on the feeds, after the shot plan fixes which feed plays when and before assembly.

**Detection.** Use the existing filler timecode work for the guest track (e.g. `Episode47/editor/output/fillers/SIB_E47_<Guest>_fillers.csv`; the model is CrisperWhisper 2, `nyralabs/CrisperWhisper2.0_large`, venv and scripts in the scratchpad `crisper` folder, see its README). For clips, run it on the host tracks too and on every feed that speaks in the clip. Keep that CSV's columns: `start,end,start_frame,end_frame,start_s,end_s,text,category,likely_filler,confidence,possible_other_mic,context` (`um_uh.csv` is the um/uh-only subset). Make these two columns explicit in the cut list (like and you know are then decided by the context judgment below):

- `category`: `um`, `uh`, `er`, `ah`, `hmm/backchannel`, `you know`, `like`, `kind of`, `sort of`, `I mean`, `so yeah`, `basically`, `cut-off word` (false start), `repetition (first copy)` (repeated word; the first copy is the filler).
- `likely_filler`: `yes` (clearly a filler, e.g. um, uh, cut-off word, repetition), `maybe` (a word that is a filler only some of the time: like, you know, kind of, sort of, I mean, so yeah, basically; decide from context), `no` (a real word, never cut). `confidence` is the model's 0-1 score. `possible_other_mic` = yes means the sound may be bleed from another speaker's mic; do not cut it from this feed.

**Modes.**
- **Default (recommended):** um, uh, er, ah, hmm, plus clear filler "like" and "you know", plus clear false starts (`cut-off word`, `repetition (first copy)`). "Clear" is decided by the context rule below.
- **Conservative (option):** um, uh, er, ah only.
- **Aggressive (option):** in addition, the other `maybe` categories (kind of, sort of, I mean, so yeah, basically) at confidence 0.6 or higher.
- The 0.6 confidence cutoff applies to the categories other than like and you know. Never cut a `no`.

**Context judgment for "like" and "you know" (model judgment, not the CSV).** The CSV's `likely_filler` is only a hint. The final call for every `like` and `you know` candidate is made by the model (an LLM pass, or the agent itself) reading the surrounding transcript sentence, with the decision, context and a one-line reason written to the cut list.
- Cut: discourse-filler "like" ("it was, like, really big"); pause-filler "you know" ("we tried, you know, a few things").
- Keep: quotative "I'm like, yes"; comparison "like a mom"; verb "I like it"; "such as" sense ("things like that"); a real clause "do you know where it is".
- Unsure: keep it. A kept filler is cheaper than a mangled sentence. After cutting, the sentence must still read correctly.

**Cut rules.**
- Cut only the filler word plus the nearest silence on one side; snap every cut to a zero crossing.
- Apply a 20-40 ms audio crossfade at each cut.
- Cut audio and video of the same feed together (never cut audio alone) so lip-sync cannot drift.
- Leave a pause of about 120 to 400 ms where the filler was; never shorter than 120 ms, never longer than 400 ms.
- Never cut inside the first 1 s of the clip (the hook, V-05).
- **Padding (V-40).** A cut must never clip a word onset or tail (in the v4 build "detailed" was cut off). Keep **30 to 60 ms outside the aligner's word boundaries** on both sides of every cut, which covers the tens-of-ms error of the speech model, and **cut in pauses**, not on the word edge. If the pause is shorter than 2 x the padding, do not cut there. After cutting, **re-transcribe each cut region** (the cut and about 1 s either side of the rendered audio) and confirm both neighboring words are intact; fix and re-check any that are not.
- **Video: Smooth Cut on every filler cut.** Apply the Smooth Cut video transition (Resolve Studio; Video Transitions > Dissolve > Smooth Cut) at each filler-word cut, with the transition duration set to the minimum Resolve allows so the cut stays quick (read the minimum from Resolve in the first build, do not guess it). Smooth Cut morphs across the cut, so it needs **handle frames on both sides**: the cut must not sit at the head or tail of the source clip, and the neighboring frames on both sides must be real media from the same feed (not another clip's frames). It does not apply across a speaker switch or a shot change; there use a normal cut. Smooth Cut replaces the old rule of hiding every cut with a punch-in; punch-ins (V-16) and illustration cutaways (V-29) stay as pacing beats, not as cut covers.
- **Audio** keeps its own 20-40 ms crossfade at each cut, independent of the video transition.
- **If the scripting API cannot add transitions:** first check the current API (`search_scripting_api` for transition calls; the documented Resolve API has not offered one). If none exists, fall back in this order: (1) have the owner apply Smooth Cut in the Resolve UI at the listed cut times from the cut list; (2) a 2-4 frame cross dissolve generated by overlapping the clip edges with the clips' handles (scriptable); (3) a punch-in cover as in V-16. Record in the cut list, per cut, which treatment was applied (`smooth_cut`, `dissolve`, `punch_in`, `none`) and why.

**Cut list.** Write every cut to a cut list file beside the clip log (`SIB_E<N>_clip<I>_cuts.csv`: feed, original start and end, category, likely_filler, confidence, mode, video treatment used, new timeline time). Every like and you know candidate is listed, cut or kept, with its decision (`cut` or `keep`), the surrounding sentence and a one-line reason. The owner can review it. Produce a before/after duration report (clip length before and after, number of cuts, seconds removed, per mode).

**Risks.**
- "like" and "you know" are real words as often as fillers. Only the context judgment cuts them, and the cut list shows every decision so the owner can review the keeps and the cuts. Conservative mode never cuts them.
- Word timings from the speech model are off by tens of milliseconds. Verify each cut by listening or by checking the waveform at the cut point; adjust before the crossfade, not after.
- Cuts change timing, so the offsets from section a still apply to the feed, but every timestamp after a cut moves.

**Captions after cuts.** Regenerate captions from the new timeline's word timestamps (re-run word timing on the cut audio or shift the original words by the cumulative cut amount and re-check). Never reuse the original caption timing.

## d. Illustration plan

**Placement rule (owner, V-29; replaces the retired V-17 "beside the speaker").** Illustrations and animations are **full-video-frame cutaways**: each one temporarily **replaces the talking head inside the main video rectangle** (the rectangle in the Brand frame tables). Audio, captions, handle, name tab and the blue frame continue unchanged. The **blue borders and margins stay empty**: only the handle in the top band, the name tab on the video's bottom edge, the hook card and the captions. No stickers or art on the borders, in either ratio.

Cutaway density (owner, V-29, V-34): target **20-30% of the clip's runtime** (not more), each cutaway **1.5-3 s**, at most one per about 8-10 s, opening and closing on the speaker, never back to back; the talking head stays the base layer. Start from one visual change every 4-6 s (a cut, a 105-110% punch-in or a text pop, V-36) and use a full cutaway only on flat stretches. **At least half of the cutaways are animated** (handwriting write-on, kinetic word pops at different positions, doodles drawing on, parallax) and the rest are static art with a pop-in or push-in. Prefer **concept metaphors** to literal objects (a plain photo of a microphone for "mic" is weak); art still follows the speaker's actual words (V-18).

Beat sheet: Each beat: start-end time (1.5-3 s), the spoken words it covers, the concept metaphor, form (layered sticker animation, kinetic text, or full-frame scene), motion (write-on, word pop, doodle draw, parallax, pop-in or push-in, V-22). Report the cutaway runtime share and the animated share in the clip log. Visuals lead the words by about 6 frames. Keep the hook card's first seconds on the speaker: no cutaway while the hook card is up (frame 0 to about 7-8 s) and none on frame 0, so the first still shows the speaker and the card.

**Style bible, shared prefix, per-layer prompts, Fusion recipes (frame-numbered), fallbacks and lessons: `references/cutaway-animation-recipes.md`.** Read it before planning beats. In short:

- Every image prompt = ONE locked **shared prefix [P]**, pasted verbatim, plus a per-layer subject line (V-19). Never alter [P] per beat. The default look is the **hand-drawn marker style** (navy marker outline, flat fills in the SIB blue palette, no die-cut border, no black outline); the earlier flat-vector-sticker block with a white die-cut border looked like clip art and is retired. The balloon caricature (block B below) stays an approved alternative when the owner asks for the show's cover look.
- A cutaway is a **scene with an idea, not an object**: write the concept metaphor first and reject one-noun subjects.
- Generate **layers** (scene, character, doodles) as transparent PNGs; build the backdrop, words, arrows, underlines and paths in Fusion. **All words are Fusion Text+ in installed fonts, never baked into images.**
- Pops lead the aligned word time by 6 frames and are written as frame numbers in the beat sheet. Keep 2.5 s or more of speaker between cutaways and end on the face.
- Design for both crops. The 9:16 rectangle is 1080x1200, so generate its scenes **portrait (about 1024x1536) or crop-safe** per the recipes file; the 16:9 rectangle is 1520x855. Keep the lower third of the visible window empty and use one recurring lead character per clip.
- Verify each cutaway's text is fully written (no truncation) before render.

**Layers (V-35).** Generate visuals **per layer**: one concept per transparent PNG (1024x1024 or 1536x1024), then animate the layers in Fusion (pop: Transform Size 0 to 110 to 100 over about 8 frames; write-on: a mask on a Merge animated left to right; doodles drawing on by a Paint or Polygon mask; parallax: layers on a Merge3D with Camera3D and Z offsets; wiggle only on emphasis). **Handwritten words are Fusion Text+ in a handwriting font, never baked into the image** (image models misspell); the style blocks stay text-free. Kinetic word pops use Text+ at different positions across the frame, with the key word at about 1.0-1.5 s into its beat. The recipes are in `references/cutaway-animation-recipes.md`.

**Branded backdrop:** a Fusion Background of the video rectangle's exact size in paper tint `#DCE8FB` (deep navy `#1E3A6E` as the alternative; owner may change), always different from the frame's `#6495ED` so the rectangle's edge stays visible. Transparent layers sit on it. Opaque full scenes (a room, a payoff image) cover it.

**Style block B, balloon caricature (alternative):**

```
Whimsical balloon-cartoon caricature in the style of the SIB podcast cover: low detail in faces, simple eyes and eyebrows, soft flat shading, bright sky-blue and white palette with brand blue #6495ED accent, thick white die-cut border, no text, no shadow, single isolated subject centered with generous margin.
```

For guests as characters in style B, follow `design/balloon-prompt.md` (attach the cover and the guest's background-removed headshot, keep the short explicit "don't change the hosts, low detail" wording). In marker-style art, characters are simple and generic; never a likeness of a real person.

Generation goes through chatgpt.com in the owner's signed-in Chrome (see `claude-in-chrome`), the same way the balloon images are made. Save each result straight into the permanent cutaway folder (see "Cutaway art is permanent"), not the repo and never a scratch folder; the owner approving the set only decides which ones the edit keeps.

**Test transparent-PNG support first** (V-21): generate one layer and check the alpha channel. `gpt-image-1` with `background=transparent` and PNG output is documented to return alpha (a prompt-only "transparent" is unreliable and "transparent backdrop" can draw a fake checkerboard); gpt-image-2 transparency is conflicting in the docs, so check the current model page. The ChatGPT app route in Chrome may not expose that parameter: if no alpha comes back, either ask the owner whether to use the API, or regenerate each layer on a flat `#00FF00` background and key it (or remove the background with `rembg`). Check edges against dark and light frames.

## e. Assembly in DaVinci Resolve

Use the Resolve scripting MCP (`run_script`; `get_docs` for the scripting skills). Open the existing `SIB_46` project (the episode's project) and create new timelines for the clip; never alter the Final timeline. Every clip and orientation gets its own timeline named `SIB_E<N>_clip<I>V` (9:16) or `SIB_E<N>_clip<I>H` (16:9), e.g. `SIB_E46_clip1V`. Never leave a default name such as "Timeline 1"; rename right after creating (`timeline.SetName`) and check the timeline list at the end.

1. Build the edit once in the `SIB_E<N>_clip<I>V` timeline at 1080x1920 (frame rate from the Final timeline). Duplicate it, rename the copy `SIB_E<N>_clip<I>H`, set it to 1920x1080, and re-lay the brand frame, crops, overlays and captions per the Brand frame table. Cuts, speaker switches, timing and caption text must stay identical between the two.
2. Place the feeds per the cut list with the offsets inside the Brand frame video rectangle; apply Transform crop and position per the face-tracking plan (Resolve's Smart Reframe or keyframed crop checked frame by frame).
3. Cutaways on the video track above the speaker, cropped to the video rectangle (a mask or crop to the exact rectangle so no illustration pixel can fall outside it), with a 6-10 frame pop-in (scale from 80% to 100% with ease-out) or a slow 100-108% push-in during the hold (V-22). Sticker cutaways sit on the branded backdrop. The handle, name tab, hook card and captions stay on tracks above the cutaway.
4. **Captions, word-by-word karaoke (V-10 to V-12).** Generate from the word-level timestamps of the post-cut timeline (section c2), never the originals. Approach: a Fusion Text+ per caption block of 1-3 words, with the spoken word highlighted by a per-word color keyframe; generate the .comp or Text+ clips by script. Fallback: build an ASS/SRT subtitle with per-word highlight (karaoke tags), burn it in via ffmpeg on the rendered video, or import it as a subtitle track. Limits: Resolve's native subtitle track styles whole captions, not single words, so word highlight needs Text+ or the ffmpeg burn; Text+ per word means many clips and slower timelines; ffmpeg burn re-encodes once. Record which approach was used. **Standard approach since E46: the ffmpeg burn in `scripts/finish_clip.py`, see "Post-Resolve pipeline".** Line length at most 42 characters, bold sans-serif, white or yellow with dark stroke, contrast 4.5:1 or better, lower third above platform buttons.
5. **Ending (V-43, V-33; owner rule, both ratios).** After the last spoken word, fade the audio out, then show the full-frame end card for **2.5 s** with a **0.3 s fade in**. It covers the whole frame, so the blue frame, tab and captions are gone while it shows. Cards, in `~/Documents/Business/Software_in_Blue/IntroOutroTransitions/`: `SIB_EndCard_9x16_1080x1920.png` for V and `SIB_EndCard_16x9_1920x1080.png` for H. Use them as they are; no spoken sign-off.
6. Build the brand frame (blue background, handle, name tab, hook card) as reusable Fusion/Text+ items so both ratios stay consistent.
7. Render both timelines H.264 (V 1080x1920, H 1920x1080) to a scratch path, then verify both per section f.

## Post-Resolve pipeline (captions, end card, audio, final encode)

Resolve renders the BODY only: name tab, cutaways, hook card, no captions, no end card (steps 4 and 5 above are done by these scripts, not in Resolve). Everything after the Resolve render is scripted in `scripts/`, with tests in `tests/test_viral_post_resolve.py`:

| Step | Script | What it does |
|---|---|---|
| 1. Word timing | `clip_words.py CLIP.mp4 OUT_words.json [--text FIXED.txt]` | whisperx: transcribe the clip's OWN audio (verbatim prompt keeps fillers such as "like", "a-"), then wav2vec2 forced alignment. Writes a plain list `[{word,start,end}]` in clip time (what `qa_name_overlap.py` reads as `caption.words_json`) and the aligned text as `OUT_words.txt`. Edit the text (names such as "Televerde", punctuation, "a-" false starts) and re-run with `--text`: forced alignment of the corrected text. Heavy: run under `~/Downloads/sib-work/.heavy.lock` via `rv64-lockrun.py`, `nice -n 15`; works offline from the local model cache. |
| 2. Captions | `burn_captions.py BODY LAYOUT OUT [--words W]` | Karaoke captions (below), one re-encode. |
| 3. End card + audio | `add_end_card.py BODY LAYOUT OUT --words W` | Audio fade-out from the last word, 2.5 s card dissolved in over 0.3 s. |
| all in one encode | `finish_clip.py BODY LAYOUT OUT [--words W] [--no-loudnorm]` | Captions + audio chain + end card + final encode in ONE ffmpeg command (use this). |

`LAYOUT.json` is the same file `qa_name_overlap.py` takes (copy `layout_V.json` / `layout_H.json`): `fmt, W, H, fps, cutaway_windows` (frames, half-open), `end_card_image`, and `caption {font, fs, cx, maxw, pad_x, pad_y, bottom_talk, bottom_cut, bottom_override [[first, last_excl, bottom]], words_json}`. The caption box ends 8 px above `bottom_*`. E46 clip 7 needed `bottom_override [[0,214,1290]]` while the host (Steve) talks, `bottom_talk` 1070, `bottom_cut` 1230 on V; H uses 828 for both (the E46 H clips measure 820 at the box bottom).

**Caption style (measured frame by frame on the delivered E46 clip 7 V and H):** Arial Black 64 px (V) / 50 px (H); white, 5 px navy stroke (about #0C1430), soft drop shadow (offset 2,3, blur 2); the spoken word yellow (about #FFE10F) and the other words white; box rgba(30,30,30,0.75), padding 16x10, radius 14, interior height 1.17 x font size, centred on cx, one line per block. Blocks hold at most 3 words and break before a word that would pass `maxw` (V 664, H 640), at a pause over 0.35 s and after a word ending in `, . ? !` (V therefore shows "you're" and "incarcerated" as two blocks, H shows "you're incarcerated"). A word turns yellow on its start frame (time x 30, rounded half up) and stays until the next word; a block stays 0.25 s after its last word, or until the next block starts; frame 0 is clean. Because this machine's ffmpeg has no libass/freetype (no ASS, no drawtext), the captions are drawn with Pillow into per-frame RGBA bands (one PNG per distinct state, one symlink per frame) and overlaid by ffmpeg.

**End card:** the card dissolves in over the HELD last body frame (alpha 0, 1/9, 2/9 ... on frames 0-9 of the card, measured on the delivered 7V), 2.5 s in all; body 1361 frames + 75 = 1436 frames = 47.867 s. The card is full frame, so the tab and captions disappear under it.

**Audio chain (V-24):** `acompressor` (-24 dB, 3:1) then `loudnorm I=-14 TP=-1.3 LRA=5` (the delivered 7V measures -14.2 LUFS, LRA 3.1, peak -1.3 dBFS; the Resolve render is about -23 LUFS, so the original chain included a loudness step, its exact settings are unknown and this one lands within 0.1 LU), then `afade` out from the last word to the end of the body (the delivered clip simply ends on the room tone, so the fade is short), then digital silence under the card. AAC-LC 48 kHz about 183 kb/s.

**Encode:** libx264 High, yuv420p, 30 fps, ABR 2700 kb/s (V) / 2430 kb/s (H), `+faststart`, `-map_metadata -1`, only the `[v]` and `[a]` maps so there is no timecode (tmcd) data stream.

**Keep the word timings (owner rule, same rules as "Cutaway art is permanent"):** the final `*_words.json` and `*_words.txt` are re-render source material. Save them in the permanent cutaway folder, `~/Documents/Business/Software_in_Blue/Episode<N>/editor/source/cutaways/c<clip>/words/SIB_E<N>_clip<clip>_words.json` (and `.txt`), written there directly, never from a scratch folder, and listed in `cutaways-manifest.csv` like the art. They sync **add-only** to the NAS and Drive with the cutaway art (`rsync --ignore-existing`, never overwrite, never delete). `clip_words.py` itself never overwrites: it stops when the `.json` or `.txt` exists (the `.txt` may hold a hand-corrected text), and `--resync` writes `*.YYYYMMDD.json` (then `-2`, `-3`) next to the old one instead. **Sync rule:** the timings belong to one specific cut (clip-time seconds of the body that was aligned). If the Resolve cut, hook card length, filler cuts or clip start change, align the new body again and save the result under a NEW dated name beside the old files; never shift old times by hand and never replace the kept file. Record in the clip log which body render (file, duration) each words file was aligned on. The finish scripts also refuse to overwrite: OUT must not exist, must not be the body and must not be a symlink; write a new name per render.

**End cards** are in `~/Documents/Business/Software_in_Blue/IntroOutroTransitions/` (`SIB_EndCard_9x16_1080x1920.png`, `SIB_EndCard_16x9_1920x1080.png`), not in an episode folder; the layout's `end_card_image` must point there and match W x H. Failures (missing layout key, placeholder path, bad words JSON, ffprobe/ffmpeg failure) print `error: <cause>` and exit 2.

Worked example (E46 clip 7 V): `clip_words.py body.mp4 c7_words.json` -> fix `c7_words.txt` ("Telaverde" -> "Televerde", commas to match the intended captions, "a-") -> `clip_words.py body.mp4 c7_words.json --text c7_words.txt` -> `finish_clip.py body.mp4 layout_c7_V.json SIB_E46_clip7V.mp4`.

Known differences from the delivered E46 clips (measured, see the PR): word starts differ from the original aligner by 1 frame on about 4% of frames, the H box is 2 px narrower on a 593 px box, the loudness chain is an approximation, the audio track ends 13 ms short of the video.


## Name overlap script

`scripts/qa_name_overlap.py` started as the clip builder's checker and has changed since (it no longer matches the builder's copy; the builder should adopt this version). Needs `ffmpeg`, `ffprobe`, numpy and Pillow. Usage:

```
python3 -I scripts/qa_name_overlap.py CLIP.mp4 LAYOUT.json [--csv out.csv] [--step 0.25]
```

- `CLIP.mp4`: the rendered V or H file. `LAYOUT.json`: that clip's geometry in the clip's own pixels (see the script's docstring for every key; an optional `tab_segments` list gives the tab box per speaker). `scripts/layout_V.json` and `scripts/layout_H.json` are the Ep 46 clip 1 layouts, kept as **templates**: copy them per clip and edit. Replace the `words_json` and `end_card_image` placeholders, and set `end_card_start_frame` to the frame where the card begins; the font path is the macOS Arial Black default. In `layout_V.json` `cx` is 540 and `maxw` 664 (the 696 px box width minus the 16 px side padding on each side) for the caption centering rule. The caption `bottom_talk` and `bottom_cut` values are the renderer's text-block bottoms; the backdrop boxes the script computes end a few px higher (V 1062 and 1222, H 820), which are the numbers in the Brand frame tables.
- Samples every `--step` seconds (default 0.25), every caption start, every cutaway start and end, and the last frame.
- Checks: (a) caption box entirely above the tab top by the margin, across the full width; (b) hook card clear of the tab while it is up; (c) cutaway art zone clear of the tab; (d) the clip ends on the end card: the layout has `end_card_start_frame` and `end_card_image`, the clip runs 2.5 s (+/- 0.1 s) past that frame, sampled frames after the fade match the card image overall and in every block of an 8x8 grid (a name tab left on the card fails), the frame 0.05 s into the card does not yet equal it (a hard cut fails; a dark last scene fading into a dark card is a blind spot that false-fails, judge it by eye), the card image is exactly the clip size (the audio fade is not checked: listen); (e) tab pixel integrity measured on the render: at most 4% of tab pixels off the fill-to-white blend line, at least 65% of them the tab fill itself, between 1% and 30% near white (the name; a white or light card over the tab fails). It does not depend on the name, so a speaker change is fine. Known blind spot: the tolerances must absorb anti-aliasing and chroma subsampling, so a foreign patch under 4% of the tab, a thin halo, or a light card over up to about a fifth of the tab can still pass; check frame grabs where it matters. Checks a to d verify the layout numbers, not rendered pixels, so keep the layout in step with the build; cutaway words are verified by frame grabs against Y 1248, the script only knows the art zone; caption centering is a separate pixel check (QA).
- Prints a pass/fail count per check and the first 25 failures; `--csv` writes every row. **Exit codes: 0 all expected checks ran and passed; 1 a check failed; 2 operational error (bad layout or arguments, ffmpeg or ffprobe failure, frame size not W x H) or an expected check produced no rows (printed as SKIPPED). A check that did not run is never a pass.**
- Tests: `python3 -I scripts/test_qa_name_overlap.py` builds small synthetic clips with ffmpeg and has 31 tests: the clean pass, a foreign object, a white card (full and a fifth), a near-white and a mid-gray cover and a wrong fill and a 10% red patch on the tab, a changed name width, `tab_segments`, caption, hook card, and art zone overlaps, a missing, wrong, too short or unreadable end card, nothing checked, a failure plus a skip, missing clip, missing layout key, bad step, empty or malformed words, an out-of-frame tab and a wrong frame size. It skips itself if no TrueType font from its candidate list is installed.

## f. QA checklist

Check against the table before handing over:

- [ ] Hook card on frame 0 at full size and opacity (export frame 0 and check it: card visible, speaker's eyes open, no half-written cutaway); the entrance does not start from empty (V-38); payoff or hook resolved by about 6 s (V-05)
- [ ] Hook card: large type, two bold lines on 9:16 (one or two on 16:9), one red phrase, white rounded box hugging the text with about 24x14 px padding (measure: box width = text width + 48, height = text height + 28, within a pixel or two) and not spanning the video edge to edge in either ratio, held to about 7-8 s then faded, and off the face, name tab and caption box in frame grabs at 0 s, 3 s and 7 s of both V and H (V-39)
- [ ] Starts mid-thought, no greeting or host question (V-03, V-04)
- [ ] Length matches the plan; 30-45 s default (V-08)
- [ ] Last 3 s carry the consequence, no outro (V-06)
- [ ] Caption contrast at least 4.5:1, highlighted word follows the spoken word, 1-3 words, at most 42 characters per line (V-10 to V-12)
- [ ] Caption backdrop: translucent dark-gray rounded box on every caption block (default rgba(30,30,30,0.75), padding about 16x10, radius about 14). Contrast measured on the blended box against the brightest sampled frames: white text at least 4.5:1 and the yellow highlight at least 4.5:1 (raise the box alpha if not); record alpha and the measured ratios in the clip log (V-37)
- [ ] 9:16 overlays: captions, hook card and cutaway words all end at Y 1248 or above; the name tab is flush on the video's bottom edge (its bottom edge touches the video's bottom edge on V; on H as built it runs 8 px past it into the same-color band; below Y 1248 on V by owner choice); bottom band Y 1470-1920 empty blue; cutaway words and key art within Y 270-1248
- [ ] **Caption centering (pixel check):** on frame grabs of the rendered V and H files (every caption chunk, at least 10 frames spread over the clip, including the widest and a wrapped chunk), find the left and right edges of the caption backdrop box from its dark-gray fill and compute its center x; it must equal the video center (V 540, H 960) within 2 px on every frame, and on V the box stays within x 192-888. `scripts/qa_name_overlap.py` does not check this; its layout's `cx` must also be 540 (V) or 960 (H) so its geometry matches
- [ ] Captions inside the video rectangle, lower part per the table, never on the blue; in 9:16 the caption bottom edge is at or above Y 1248 and the box is within x 192-888 (V-30); on 16:9 a 48 px margin; checked on a phone-size preview (V-12); run every check on both V and H
- [ ] Face upper-middle in every shot; switch to the active speaker (V-13, V-14)
- [ ] No static shot over about 7 s, no speaker alone over about 8 s (V-15, V-16)
- [ ] Cutaway text complete: every Fusion text and write-on in each cutaway is fully written (no truncated word, no unfinished stroke) before the render; scrub the last frames of each cutaway at full size
- [ ] Cutaway budget: 20-30% of runtime, each 1.5-3 s, at least half animated, concept metaphors rather than literal objects, handwritten words are Text+ not baked into images (V-29, V-34, V-35)
- [ ] Ending (V-43), V and H: audio faded out after the last word, then the full-frame end card of the right ratio for 2.5 s with a 0.3 s fade in; no spoken sign-off
- [ ] Cutaways: each 1.5-3 s, opens and closes on the speaker, fully inside the video rectangle; no illustration pixels outside the rectangle (the blue borders and margins hold only the handle, name tab, hook card and captions; check frame grabs of every cutaway in V and H); no text inside art, no invented facts (V-18, V-29)
- [ ] Audio about -14 LUFS integrated, no clipping, works muted (V-24)
- [ ] No timeline named "Timeline N" remains in the project; the clip's timelines are `SIB_E<N>_clip<I>V` and `SIB_E<N>_clip<I>H`
- [ ] Both exports exist as `~/Documents/Business/Software_in_Blue/Episode<N>/SIB_E<N>_clip<I>V.mp4` and `...H.mp4`: V is 1080x1920, H is 1920x1080, same cuts and captions (V-23)
- [ ] Handle is black, centered in the band above the video: the gap above and below the handle is about equal (within about 10%) in both V and H, and it does not touch the video edge
- [ ] **Name overlap QA (mandatory, V-41, V-42).** Nothing may overlap or cover the person's name: the caption box, hook card, cutaway art zone and words, must not intersect the name tab's bounding box (the full-frame end card of V-43 replaces the tab and is checked against its image instead), the captions end at least 24 px above the tab's top edge, and the tab pixels are intact. Run `python3 -I scripts/qa_name_overlap.py CLIP.mp4 LAYOUT.json --csv out.csv` on the rendered V and H files (see "Name overlap script" above) and attach the summary; the exit code must be 0 (2 means a skipped check or an operational error, not a pass). The script checks the layout's art zone, so also grab frames of every cutaway and confirm its words end at Y 1248 or above. Also run a **long-name test** (a 20+ character name, e.g. "Christopher Montgomery-Smith", shrunk to one line per the worst-case tab policy) with the captions and hook card visible, and view the frames.
- [ ] **Speaker tab guard (mandatory).** Rules (owner): the tab always shows the speaker's FIRST AND LAST name (no first name only; titles such as "Dr.", credentials such as "PhD", "M.D.", "MBA", "CPA", "Esq." and middle initials are dropped, "Roberta Kang M.D." shows "Roberta Kang"; surname particles and generational suffixes such as "de la Cruz" or "Jr." stay; a middle name such as "Jo Ann Smith" or "Roberta Lenger Kang", a first-name particle such as "La Toya", or an implausible last name (digit, dot, all capitals) is never guessed and fails until `guest.tab_name` or `episode.tab_names` in the metadata gives the tab name; set `guest.tab_name` or `episode.tab_names` in the metadata to override); the tab text must match exactly apart from case, spaces and punctuation; the per-person StreamYard source file names (`SIB_E<N>_sy_local_<first-name>_audio.wav`) are authoritative for who is who; tooling never guesses, so an unknown speaker or full name is a failure. Exactly one tab at any time, and it may switch up to 0.5 s BEFORE and up to 1 s AFTER the speaker changes (the previous speaker's name may linger within that 1 s only if that speaker stopped no more than 1 s before the new turn began; the next speaker's may show within the last 0.5 s; a blank tab is fine for the first 1 s of any segment, including the first of the clip). Own-name rule: every speaker segment of 0.8 s or more must show that speaker's own name at some sample from its start to 0.5 s after it ends; the pre-roll does not count, so a name shown only before the turn while another name stays for the whole turn fails; in a gap, only the name of someone speaking within 1 s either side may stay up. A stacked or garbled tab, any other name, a missing tab, or a switch earlier or later than that all fail (E42 clip 14 V had three tabs stacked). Names that need more than first and last ("La Toya Jackson", four-part names) need `tab_name` in the metadata, and two people may not share a tab name. Run on every rendered V and H, with per-person audio aligned to the clip: `python3 -m scripts.podcast_lib.clip_tabs check-clip-tabs --clip CLIP.mp4 --box x,y,w,h --audio chad=CHAD.wav --audio steve=STEVE.wav --audio <guest>=GUEST.wav (one track for every host and guest named in the metadata, else it fails) --meta episodes/Episode<N>/SIB_E<N>_metadata.yaml`. `--box` is the tab region from the layout. Exit 0 is the pass; exit 1 lists the failing times or says the check could not run, which is not a pass. It uses macOS Vision OCR (or `--templates` clean tab images off macOS); OCR accuracy on real clips is unverified, so look at the frames it names. Known limits: names are compared with spaces, hyphens and punctuation removed ("Jo Ann" equals "Joann"); the OCR line count is not the tab count; identical stacked text and tabs outside `--box` still pass. A cached Vision helper is only run if it is owned by you, not group or world writable, in a 0700 directory; otherwise it is rebuilt.
- [ ] Hook card and name tab do not intersect: grab frames at 0 s, 3 s and 7 s of both V and H (while the card is visible) and check the two boxes have no overlap and a gap of at least 24 px
- [ ] Name tab blends with the band: sample the RGB of the tab fill and of the blue band beside or below it on a frame grab, in V and H: identical (`#6495ED`, 100, 149, 237); zoom on the tab's edges and confirm no white pixels, outline or halo (including after scaling and the final encode, where chroma subsampling can tint the edge; check the rendered file, not the project)
- [ ] Name tab fits its text: on a zoomed frame grab, the name sits inside the box with visible margin on all four sides (box sized from measured text width and height plus padding), and the same holds for a long-name test
- [ ] Brand frame on both: handle `@softwareinblue` visible for the whole clip, correct speaker name tab (Futurama, white on `#6495ED`, lower-left, flush on the video's bottom edge), hook card with at most 8 words and one red phrase, positions within the Brand frame table
- [ ] No watermark from any other app (V-23)
- [ ] Filler QA: re-run the transcriber on each rendered clip's audio; no um/uh left, and list any remaining fillers (kept `like`/`you know` are expected and are listed with reasons in the cut list) in the clip log; cut list and before/after duration report exist (V-28)
- [ ] Cut padding: every cut keeps 30-60 ms outside the aligner word boundaries and sits in a pause; the transcriber re-run on each cut region (cut plus about 1 s either side) shows both neighboring words intact, none clipped (V-40)
- [ ] Cuts: crossfaded, pauses 120-400 ms, none inside the first 1 s, every filler cut has the Smooth Cut transition (or the recorded fallback) at the minimum duration, handles present, captions match the new audio
- [ ] Smooth Cut QA: view the frames around a sample of cuts (about 10 or every cut if fewer, including the longest filler removed) and check for face-morphing artifacts (warped mouth, eyes, glasses, headset edges, double outlines); fix or replace the treatment on any bad cut and log it
- [ ] Verbatim hook quote matches the transcript
- [ ] Hook quote and card quote score at least 5 of 8 on the section b2 checklist (card text at most 45 characters, highlight picked by the b2 rules)

- [ ] **Cutaway art saved (owner rule).** `python3 -m scripts.podcast_lib.cutaway_check` exits 0 for this episode's clip timelines: every Loader path is under `Episode<N>/editor/source/cutaways/`, in the manifest, and synced to the NAS (and Drive) by hash; nothing points at `/tmp` or a scratchpad

Any failure: fix it, re-render, re-check. Do not hand over with an open item; if one stays open, list it.

## g. Outputs

- Final files go to `~/Documents/Business/Software_in_Blue/Episode<N>/` as `SIB_E<N>_clip<I>V.mp4` (9:16, 1080x1920) and `SIB_E<N>_clip<I>H.mp4` (16:9, 1920x1080), N the episode number, I the clip number (e.g. `Episode46/SIB_E46_clip1H.mp4`). They are drafts until the owner approves.
- **A re-render overwrites that clip's own two files and nothing else.**
- **Clip numbering.** I is the next number with no `SIB_E<N>_clip<I>V.mp4` or `H.mp4` in the episode folder. Before choosing it, also read the clips sheet, the metadata YAML `clips[].number` and the editor's delivered clips; never overwrite a file this clip did not make, and tell the owner about a clash. Open question for the owner: should viral clips share the clips sheet's numbering? Provisional: take the next free number, and record the sheet clip number in the clip log when the clip is a re-cut of a sheet clip.
- Write the filler cut list and duration report to `Episode<N>/editor/output/viral/` (section c2); these working files are not final files.
- Write a short clip log there too: chosen moment and timestamps, offsets, V-rules and style used, caption approach, any QA exceptions. `sib-viral-trends` uses these logs to compare results by rule.
- Never publish or schedule; the owner decides, then `sib-publish-clips` and `sib-social` apply.
- Delete scratch intermediates (see Disk rule), but never the cutaway art, the manifest or their NAS and Drive copies.

## h. Hand off (last step)

Once QA passes and the render is final (if the owner is still asking for changes, wait), run the `sib-clip-manifest` skill for the clips made here: it uploads the V and H files to Drive (not shared), records them in the clip manifest on the `clip-manifests` branch and creates their Asana tasks in Needs approval. This posts and schedules nothing. The work is not done until it succeeds; if it fails, say which step failed.

## Retro

After each clip, record in the clip log what to improve: where the process was slow, which V-rule was hard to meet, which tool failed (transparency, face tracking, caption approach), and any rule that looked wrong. Pass rule concerns to `sib-viral-trends` as input for the next review; do not edit the table here.
