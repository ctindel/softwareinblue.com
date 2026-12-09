---
name: sib-viral-clips
description: Use when making a vertical 9:16 viral clip from a finished SIB episode: finding moments, planning shots and illustrations, assembling in DaVinci Resolve with word-highlighted captions, and delivering a draft for owner review.
---

# sib-viral-clips

Turns a finished "Can I get that software in blue?" episode into vertical clips with a text hook, active-speaker switching, illustration overlays and word-by-word karaoke captions. Rules live in `references/virality-table.md` (IDs V-01 and up); this skill cites them by ID and does not copy them. Rules change through `sib-viral-trends`. Copy for the post itself: `sib-social`.

Output is always a **DRAFT** in the episode's `editor/output/viral/` folder for owner review. Never publish, schedule or post anything.

## Disk rule

Disk is tight. Never copy the source video. Reference sources in place. Write intermediates (cut audio, frames, generated PNGs) to a scratch folder and delete them when the clip is done. Keep only the final render and the clip log.

## a. Inputs

- Finished episode mp4 (Final timeline render).
- Transcript with word-level timestamps (`sib-transcribe`).
- Individual StreamYard local feeds in the episode's `editor/source/streamyard/local` folder.
- Per-person offset from each feed to the Final timeline. Find it by audio cross-correlation with the Final mix and verify by checking a clap or word at two points; record offsets in the clip log. If a feed cannot be aligned, say so and stop.

## b. Moment finding

Rank by the selection rules: V-01 (one claim, number, opinion or story turn), V-02 (start at the payoff), V-04 (cold open), V-06 (self-contained arc ending on the consequence), V-08 (length). Favor a question-then-answer or a solo statement.

- Hook quotes are **verbatim** from the transcript. Never paraphrase.
- Per V-03, drop the host question or turn it into on-screen text of at most 8 words.
- List 5-8 candidates, each: start-end timestamps, speaker sequence, hook line, one-line arc, score with reasons (which V-rules it meets), length.
- **Ask the owner to pick** before spending time on shots or art.

## c. Shot plan

A cut list for the chosen moment:

- Start on the guest's strongest word (V-02); remove dead air with jump cuts (V-15).
- Use each speaker's own camera feed, with the per-person offset applied.
- Face-tracked 9:16 crop per feed, face upper-middle (V-13). A fixed center crop is not acceptable.
- Switch to the active speaker, all feeds cut at the same frames (V-14).
- Text hook on screen by 1 s (V-05).
- No shot static over about 7 s and no speaker alone over about 8 s without a visual change (V-15, V-16).

## d. Illustration plan

Beat sheet: one illustration beat every 3-8 s, placed beside the speaker and off the face (V-17), illustrating the speaker's literal words (V-18). Each beat: start-end time, the spoken words it covers, subject, placement, treatment (small overlay by default; full-frame only 3-8 s, opening and closing on the speaker). Visuals lead the words by about 6 frames.

Every image prompt = ONE locked style block, pasted verbatim, plus a subject line (V-19). Never alter the block per beat. The owner picks one style per clip.

**Style block A, flat vector sticker (default):**

```
Flat vector sticker illustration, bold flat colors, clean uniform outlines, thick white die-cut border around the subject, no text, no letters, no shadow, no background, single isolated subject centered with generous margin, accent color brand blue #6495ED.
```

**Style block B, balloon caricature:**

```
Whimsical balloon-cartoon caricature in the style of the SIB podcast cover: low detail in faces, simple eyes and eyebrows, soft flat shading, bright sky-blue and white palette with brand blue #6495ED accent, thick white die-cut border, no text, no shadow, single isolated subject centered with generous margin.
```

Prompt = `<style block> Subject: <what the speaker literally describes>.` Do not use the words "transparent backdrop" or "grid pattern" (V-20). For guests as characters in style B, follow `design/balloon-prompt.md` (attach the cover and the guest's background-removed headshot, keep the short explicit "don't change the hosts, low detail" wording).

Generation goes through chatgpt.com in the owner's signed-in Chrome (see `claude-in-chrome`), the same way the balloon images are made. Save each result under a scratch folder, not the repo, until the owner approves the set.

**Test transparent-PNG support first** (V-21): generate one sticker and check the alpha channel. If transparency is not delivered, regenerate on a flat solid background color and remove it with `rembg`, or a chroma key in Resolve. Check edges against dark and light frames.

## e. Assembly in DaVinci Resolve

Use the Resolve scripting MCP (`run_script`; `get_docs` for the scripting skills). Open the existing `SIB_46` project (the episode's project) and create a **new timeline** for the clip; never alter the Final timeline.

1. Set the timeline to 1080x1920, frame rate from the Final timeline.
2. Place the feeds per the cut list with the offsets; apply Transform crop and position per the face-tracking plan (Resolve's Smart Reframe or keyframed crop checked frame by frame).
3. Overlays on upper video tracks with a 6-10 frame pop-in (scale from 80% to 100% with ease-out) and slow scale during hold (V-22).
4. **Captions, word-by-word karaoke (V-10 to V-12).** Generate from the transcript's word-level timestamps. Approach: a Fusion Text+ per caption block of 1-3 words, with the spoken word highlighted by a per-word color keyframe; generate the .comp or Text+ clips by script. Fallback: build an ASS/SRT subtitle with per-word highlight (karaoke tags), burn it in via ffmpeg on the rendered video, or import it as a subtitle track. Limits: Resolve's native subtitle track styles whole captions, not single words, so word highlight needs Text+ or the ffmpeg burn; Text+ per word means many clips and slower timelines; ffmpeg burn re-encodes once. Record which approach was used. Line length at most 42 characters, bold sans-serif, white or yellow with dark stroke, contrast 4.5:1 or better, lower third above platform buttons.
5. Render vertical 1080x1920 H.264 to a scratch path, then verify per section f.

## f. QA checklist

Check against the table before handing over:

- [ ] Text hook visible by 1 s; payoff or hook resolved by about 6 s (V-05)
- [ ] Starts mid-thought, no greeting or host question (V-03, V-04)
- [ ] Length matches the plan; 30-45 s default (V-08)
- [ ] Last 3 s carry the consequence, no outro (V-06)
- [ ] Caption contrast at least 4.5:1, highlighted word follows the spoken word, 1-3 words, at most 42 characters per line (V-10 to V-12)
- [ ] Captions clear of platform buttons on a phone-size preview (V-12)
- [ ] Face upper-middle in every shot; switch to the active speaker (V-13, V-14)
- [ ] No static shot over about 7 s, no speaker alone over about 8 s (V-15, V-16)
- [ ] Overlays off the face, no text inside art, no invented facts (V-17, V-18)
- [ ] Audio about -14 LUFS integrated, no clipping, works muted (V-24)
- [ ] 1080x1920, no watermark from any other app (V-23)
- [ ] Verbatim hook quote matches the transcript

Any failure: fix it, re-render, re-check. Do not hand over with an open item; if one stays open, list it.

## g. Outputs

- Render the draft to `<episode>/editor/output/viral/` as `SIB_E<N>_Viral_<clip-number>_DRAFT.mp4`. Draft status stays until the owner approves.
- Write a short clip log beside it: chosen moment and timestamps, offsets, V-rules and style used, caption approach, any QA exceptions. `sib-viral-trends` uses these logs to compare results by rule.
- Never publish or schedule; the owner decides, then `sib-publish-clips` and `sib-social` apply.
- Delete scratch intermediates (see Disk rule).

## Retro

After each clip, record in the clip log what to improve: where the process was slow, which V-rule was hard to meet, which tool failed (transparency, face tracking, caption approach), and any rule that looked wrong. Pass rule concerns to `sib-viral-trends` as input for the next review; do not edit the table here.
