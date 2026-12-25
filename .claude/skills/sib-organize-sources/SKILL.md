---
name: sib-organize-sources
description: SIB atomic step: identify, rename and move a new episode's editor source files (StreamYard cloud and local recordings, QuickTime backups) into the Episode<N>/editor/source layout and report what is missing. Use when the user has downloaded or received an episode's recordings and wants them organized.
---

# sib-organize-sources

Root: `/Users/ctindel/Documents/Business/Software_in_Blue/Episode<N>/editor/source`. Also create `Episode<N>/editor/output`. Files usually start in `~/Downloads`.

## Layout

| File | Destination under the root |
|------|----------------------------|
| StreamYard cloud video | `streamyard/cloud/SIB_E<N>_sy_cloud_video.mp4` |
| StreamYard local webcam video | `streamyard/local/SIB_E<N>_sy_local_<first-name>_video.mp4` |
| StreamYard local audio | `streamyard/local/SIB_E<N>_sy_local_<first-name>_audio.wav` |
| QuickTime backup | `quicktime/SIB_E<N>_<who>_qt.<ext>` |

`cutaways/` (art for clips, with `cutaways-manifest.csv`) also lives in `editor/source/`; it is made later by `sib-viral-clips` and must be left alone here.

`<first-name>` and `<who>` are lowercase first names, except that Chad is `ctindel` in `quicktime/` only (he stays `chad` in `streamyard/local/`).

## Expected per episode

Participants are the hosts (Chad, Steve) plus each guest.

- One StreamYard cloud video (all talking heads, merged audio).
- One StreamYard local webcam video per participant.
- One StreamYard local audio per participant, if downloaded (E46 had wav, E45 did not).
- One QuickTime backup audio per participant (usually; third backup).

## Steps

1. Identify each file by name AND content. Run `ffprobe` for video/audio streams, resolution and duration. StreamYard local names contain the participant name and `webcam`. Decode the last 10 seconds (`ffmpeg -v error -nostdin -sseof -10 -i <file> -f null -`) and check with `lsof` that nothing is still writing it.
2. Show the old -> new plan.
3. Move with `mv -n`. After each move, check the destination size equals the source size.
4. Report old -> new, durations, and everything missing or suspicious.

## Rules

- If anything is unclear (who, which kind, a duplicate, a duration that does not match the cloud recording), ASK the user. Never guess. StreamYard files should match the cloud duration within a few seconds. QuickTime recordings are started and stopped by hand, so report their difference and ask if it is large enough that part of the episode may be missing.
- Do not move a file that fails a check (unreadable, wrong streams, truncated, still downloading, such as `.crdownload`). Report it.
- For every expected file not found, tell the user exactly which one and ask them to confirm it does not exist.
- Rename and move only: never transcode, overwrite or delete. Keep the original extension.
- One exception to never transcode: after the move, convert any `.aif`/`.aifc` QuickTime audio to `.m4a` beside it (`ffmpeg -nostdin -n -i <in> -c:a aac -b:a 256k <out>.m4a`, keeping sample rate and channels). Check the duration matches within 0.1 s. Keep the original.
- Do not touch other apps' files or anything not matched to this episode.
