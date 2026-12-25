---
name: sib-publish-transcript
description: SIB atomic step: render the episode's speaker-labelled WebVTT transcript into the site folder and list it in the manifest that adds the podcast:transcript tag to the Podtrac feed. Use when only the transcript publish of a release should run or be checked, or after fixing speaker names.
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

It FAILS (writes nothing) when a speaker still has a generic `SPEAKER_NN` label, the transcript has no text, or the VTT is over 5 MB. Fix: `python3 podcast.py label <EPISODE> SPEAKER_00=Name ...`, review the text, then `python3 -m scripts.podcast_lib.release retry <EPISODE> publish_transcript`. The transcript is public: check it for names, profanity and anything the guest should not have published before the deploy is approved.

`verify_podtrac_feed` later checks the live item has the tag and that the .vtt URL answers 200.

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
