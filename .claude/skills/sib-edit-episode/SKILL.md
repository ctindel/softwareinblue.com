---
name: sib-edit-episode
description: SIB atomic step: sync an episode's organized source recordings, build the DaVinci Resolve project and timeline with intro, content cuts and outro, and render beta cuts. Use when the user wants an episode edited or a new beta rendered, after sib-organize-sources.
---

# sib-edit-episode

Root: `/Users/ctindel/Documents/Business/Software_in_Blue`. Inputs are in `Episode<N>/editor/source` with the layout of `sib-organize-sources`; run that skill first if files are missing or misnamed. Drive Resolve through the DaVinci Resolve MCP tools, and check the scripting API before calling a method. Only one agent may use Resolve at a time.

## Take-over rule

Once the owner takes over a timeline (they say so, or it has hand edits), never rebuild or overwrite it. Rendering it is fine. If you cannot tell whether it was touched, ASK.

## Steps

1. Sync the sources.
2. Report offsets and drift, then STOP until the owner has spot-listened and approved.
3. Build the timeline from a cut list.
4. Turn on the gate.
5. Render a beta.

## 1. Sync

- The reference is the StreamYard cloud audio. Everyone claps; use the clap for the initial offset.
- Sync every source to the reference, webcam videos included. Check several checkpoints spread through the episode (at least start, middle and end), not only the clap, and correct drift.
- Render aligned copies beside the originals as `<original-name>_aligned.<ext>`, starting at cloud time 0 and padded to the cloud duration. Never modify or overwrite an original (`ffmpeg -nostdin -n`).
- Re-measure each aligned copy at the same checkpoints. Aim for a residual within one frame (33 ms).
- Report per source: offset, drift, residual at each checkpoint, and anything that did not sync.

## 2. Resolve project

Project and timeline are both named `SIB_E<N>`, 1920x1080 at 30 fps (set before adding any media). If either already exists, apply the take-over rule.

| Track | Content | State |
|-------|---------|-------|
| V1 | cloud video | on |
| V2.. | local webcam videos: Steve, Chad, guests | disabled |
| top video track | FX: intro, outro, transition | on |
| A1 | cloud audio (sync reference) | muted |
| A2 | Steve | on |
| A3 | Chad | on |
| A4.. | one per guest | on |
| last audio track | FX audio | on |

- Per person on A2..: use the QuickTime audio first; otherwise the audio from that person's StreamYard local video. Say which was used.
- Use the aligned copies everywhere, including the cloud files if they were re-rendered.
- All clips are unlinked (`SetClipsLinked(items, False)`).
- The disabled V2.. tracks still receive every content cut; they are used for clips later.

## 3. Cuts and FX

The scripting API has no razor or split. Write a cut list (keep segments, in cloud time), then construct the timeline by appending every keep segment to every track (`AppendToTimeline` with `startFrame`, `endFrame`, `trackIndex`, `recordFrame`, `mediaType`). Check on the first segment whether `endFrame` is inclusive, and afterwards that all tracks have the same cut points. Save the cut list in `Episode<N>/editor/output/`.

### What to cut

- Cut production-related talk that is not part of the show, for example the host telling the guest not to touch the microphone.
- If a guest says something like "I shouldn't have said that" or "I want to cut that" (or any similar phrasing), do NOT cut on your own. Tell the owner the timecode and the quote, and ask whether to cut.
- Cut filler words (um, uh and the like) in the main episode.
- Shorten long pauses, but keep them natural, far less tight than in clips: a pause over 1.5 s between words becomes about 0.7 s. Pauses of 1.5 s or less stay as they are.
- Cut in pauses and on word boundaries; never clip a word.
- Also cut pre-show and post-show talk and restarts.
- No cut-list approval is needed before `beta0`. Still report the cuts with the beta.

### Smooth cuts

- At every content cut, add a Smooth Cut transition on V1, the visible video track, as short as Resolve allows (1 frame if it does).
- Add it on V1 only: not on audio, FX or the disabled V2.. tracks.
- It must not change any clip's position or length. Afterwards, check that all tracks still have the same cut points and sync.
- `TimelineItem.AddTransition` takes `type`, `category`, `position`, `alignment` and `duration`. The "Smooth Cut" name, its category and the minimum duration are UNVERIFIED: check the result, and if it cannot be added, tell the owner.
- No punch-in or punch-out jumps in the main episode; those are for clips.

### Intro, outro, transition clip

- Intro: `IntroOutroTransitions/SIB_Intro_Video_1080p.mp4` (10.1 s), then straight into "Hey everybody welcome to episode ...". The first keep segment starts there.
- Outro: `SIB_Outro_Video_1080p.mp4` (60 s), video and audio, starts 17 s before the end of the last spoken word. It replaces the main picture while the dialogue continues underneath, so the music beat lands as talking ends.
- Transition: `SIB_Transition_Clip.mp4` only where a cut changes topic abruptly. Judgment call, not required.
- The intro and outro are 24 fps; check their length and sound on the 30 fps timeline.

## Speaker identity and name tabs

Clips cut from this timeline carry a name tab (see `sib-viral-clips`). Rules (owner):

- The tab always shows the speaker's FIRST AND LAST name.
- The per-person StreamYard source file names (`sy_local_<first-name>`) are authoritative for who is who. Keep one audio track per person, named by that person, so a clip's speaker timeline can be built from it.
- Never be unsure who is speaking: if two tracks are too close to tell, or a person's full name is not in the episode metadata, stop and ask the owner. Do not default to the last speaker or to a first name.
- After a clip is rendered, run the tab check: `python3 -m scripts.podcast_lib.clip_tabs check-clip-tabs --clip CLIP.mp4 --box x,y,w,h --audio <first>=<per-person audio aligned to the clip> ... --meta episodes/Episode<N>/SIB_E<N>_metadata.yaml`. It fails on a stacked or garbled tab, a wrong name, a missing tab, or a switch later than 1 s after the speaker changes. Report its result with the render.

## 4. Audio

Only the Fairlight Dynamics gate on the dialogue tracks actually used (A2..). No other processing, no level changes.

`Project.ApplyFairlightPresetToCurrentTimeline` exists, but it is UNVERIFIED that a saved preset carries per-track gate settings. Unless that has been verified, ask the owner to turn the gate on by hand. Do not report the gate as applied without confirming it.

## 5. Render

Render to `~/Downloads` as `SIB_E<N>_beta<K>.mp4`, starting at `beta0`, with the next unused `K`. Never overwrite a render. The owner renames the accepted one to `_Final`; never do that yourself.

Before rendering, check that V2.. are disabled and A1 is muted. Report the path, duration, audio source per person, cuts made, and anything not done.

## Cutaway art

Any cutaway or overlay image a timeline uses lives permanently in `Episode<N>/editor/source/cutaways/` (with its manifest, synced add-only to the NAS and Drive), and Resolve and Fusion Loaders reference that path, never `/tmp` or a scratchpad. The rule, the sync and the check are in `sib-viral-clips` ("Cutaway art is permanent").

## Open questions

Not decided yet. Ask the owner before the first beta; do not choose.

- How is the stop-rule for loudness handled?
