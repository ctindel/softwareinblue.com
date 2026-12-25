---
name: sib-publish-transcript
description: SIB atomic step: render the episode's speaker-labeled WebVTT transcript into the site folder and list it in the manifest that adds the podcast:transcript tag to the Podtrac feed. Use when only the transcript publish of a release should run or be checked, or after fixing speaker names.
---

# sib-publish-transcript

All logic lives in `scripts/podcast_lib/release/` (`transcripts.py`, step `publish_transcript`). This skill never reimplements it, never edits the state file by hand, and relays command output verbatim.

## Command

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --only publish_transcript --json
```

## What it does

Needs the `transcribe` step done and the Anchor RSS to have the episode (`wait_anchor_feed` records its guid). Reads `transcript.json` and `speakers.json` of the latest run under `/tmp/sib/artifacts/Episode<N>/`, renders `hugosite/static/transcripts/episode<N>.vtt` (WebVTT, one cue per segment, `<v Name>` voice tags so Apple Podcasts shows the speaker) and upserts the entry for the Anchor guid in `hugosite/static/transcripts/transcripts.xml`. At build time `hugosite/anchor-podtrac-rss-transform.xsl` adds `<podcast:transcript url="https://www.softwareinblue.com/transcripts/episode<N>.vtt" type="text/vtt" language="en"/>` to each listed item (and skips an item whose feed already carries a transcript tag). Local repo files only; nothing is committed or pushed here: `site_deploy` commits the two files with the rest of the release, so run this step before the deploy.

Idempotent: done when the committed VTT and manifest entry exist for the guid (and equal a fresh render while the run folder still exists); a rerun changes nothing.

Cues: one per transcript segment; when the words inside a segment carry another speaker the cue is split at the speaker change (consecutive words of one speaker stay one cue), so nobody is credited with a line they did not say.

It FAILS (writes nothing) when a speaker still has no real name, the transcript has no text, `transcript.json` is malformed (not an object, missing/NaN start or end, segments out of order, wrong types) or the VTT is over 5 MB. **An unnamed speaker blocks `site_deploy` entirely**: `site_deploy` depends on this step, so the deploy, the push and every step behind it wait until the speakers are named. "No real name" means still `SPEAKER_NN` (also when `label` mapped it to a `SPEAKER_NN` name) or a generic placeholder, case-insensitive: `Unknown`, `Speaker 2`, `Speaker A`, `SPK_1`, `Host`, `Co-Host`, `Narrator`, `Person 1`, `Interviewer`, `Interviewee 2`, `Guest 3`, `Participant`, `Anonymous`, `Moderator`, `Presenter`, `Panelist`, `Caller`, `Announcer`. Real names that merely start alike (`Hosta Lee`, `Guest Lecturer Jane Roe`) pass. Fix: `python3 podcast.py label <EPISODE> SPEAKER_00=Name ...` (or, for a malformed `transcript.json`, re-run the `transcribe` step), then `python3 -m scripts.podcast_lib.release retry <EPISODE> publish_transcript`.

## Automatic content scan (no human review on a clean file)

Before writing anything the step scans the VTT text for: email addresses (also fullwidth `＠` and non-ASCII local parts), phone numbers (dashes of any kind incl. U+2011/U+2013, and 10 contiguous digits in NANP shape), social security number shapes (`ddd-dd-dddd`), card numbers (13-19 digits that pass a Luhn check), key/token-like strings (`sk-`, `sk_live_`/`pk_live_`, `whsec_`, `AKIA`, `ghp_`, `xox`, JWT shape, long hex/base64), URLs with credentials, Whisper hallucinations ("Thanks for watching", "Subtitles by", and the same 4+ word line 3+ times in a row by ONE speaker, or any line 8+ times; short backchannel like "Yeah. Yeah. Yeah." and repeats across speakers are fine), and `off the record` markers. A cue longer than 5000 characters is not scanned: it is flagged itself as `suspicious very long unbroken run` (fails closed; this also keeps the scan linear-time against pathological input). No flag: the step passes untouched. Any flag: nothing is written, the step goes to needs-user (`transcript_flags_ack`, exit 5) and lists each flagged line as `timestamp  reason` ONLY. The cue text is never printed or stored (the message lands in state and logs); open the VTT at that timestamp to look. Then either fix the transcript (re-run `transcribe`, edit, re-run this step) or, if the lines are fine to publish, a person records the override for exactly that file:

```bash
python3 -m scripts.podcast_lib.release set <EPISODE> transcript_flags_ack=<sha256 printed by the step>
```

`set` of this key needs a one-time human token (`status --token --for set:transcript_flags_ack`), so an agent cannot wave its own flags through. The ack is bound to the sha256 of the VTT: any change to the transcript voids it and the scan runs again.

## Known limits of the scan (heuristics, not a guarantee)

Not detected: digits spoken as words ("four one five five five five..."), spelled-out emails ("chad at example dot com"), letter-only secrets, phone numbers split by other words, 10-digit numbers outside NANP shape. 10-digit contiguous numbers that look like a US phone (`[2-9]dd[2-9]dddddd`) ARE flagged, so a 10-digit ID of that shape false-positives; the ack path is the way past. A human listens to anything the scan cannot see.

## Runs that started before this step existed

A run whose `site_deploy` is already done is not touched, and that includes `retry publish_transcript --force`, which is still skipped unless `transcript_backfill=1` is set first: this step finishes as `done` with the message "skipped: ..." and writes nothing (files written after the deploy would sit uncommitted). To publish a transcript for such an episode anyway: `release set <EPISODE> transcript_backfill=1`, `release retry <EPISODE> publish_transcript --force`, then redeploy with `release retry <EPISODE> site_deploy --force` (needs the usual go). Runs that have not reached `site_deploy` simply run the step in order.

`verify_podtrac_feed` later checks that the live item has the tag, that the .vtt URL answers 200, and that EVERY entry in the committed `transcripts.xml` (not only this episode's) is on its live feed item; a malformed manifest at build time would otherwise silently drop the earlier tags. The `Content-Type` of the .vtt is not checked yet (deferred).

## Backfill list (reads only, transcribes nothing)

```bash
python3 -m scripts.podcast_lib.release.transcripts backfill-list
```

Lists feed items without a published transcript, with audio URL and duration.

## Exit codes

| Exit | Meaning | What to do |
|------|---------|------------|
| 0 | done | report the printed lines; go to the next step |
| 3 | waiting / running, or another release command holds the lock | run the same command again after `wake_in` seconds |
| 5 | needs the user | run the `sib-intake` skill, then this command again |
| 1 | failed | relay the printed message verbatim (it names the fix); stop |
| 2 | no state file or bad arguments | read the printed message. Only if it says `No release state` run `python3 -m scripts.podcast_lib.release init <EPISODE>` |

## Next step

`sib-site-deploy`
