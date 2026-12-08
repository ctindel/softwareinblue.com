---
name: sib-wait-anchor-feed
description: SIB atomic step: check whether the Anchor/Spotify RSS feed contains the new episode. Use when waiting for or checking the RSS after a Spotify publish, before any site deploy.
---

# sib-wait-anchor-feed

All logic lives in `scripts/podcast_lib/release/`. This skill never reimplements it, never edits the metadata YAML or the state file by hand, and relays command output verbatim.

## Command

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --only wait_anchor_feed --json
```

## What it does

Polls `https://anchor.fm/s/554c0a2c/podcast/rss` for an item with `<itunes:episode>` equal to the episode number (fallback: guest name in the title, but never an item that was already in the feed when the release was initialised: `init` records the baseline guids and item count, and the feed must have grown). Records guid, title and the time it first appeared. Times out 24 hours after the later of the first check and the scheduled `publish_at`. **The site must not be deployed before this step is done**: the Amplify build copies this feed into the Podtrac feed.


## Exit codes

| Exit | Meaning | What to do |
|------|---------|------------|
| 0 | done | report the printed lines; go to the next step |
| 3 | waiting / running; also a selected step queued behind a wait outside the selection, or another release command holds the lock (`wake_in` 60) | run the same command again after `wake_in` seconds |
| 5 | needs the user | run the `sib-intake` skill, then this command again |
| 4 | blocked (integration pending) | relay the printed message verbatim; stop |
| 1 | failed | relay the printed message verbatim (it names the broken link); stop |
| 2 | no state file, bad arguments, or a refused `go` | read the printed message. Only if it says `No release state` run `python3 -m scripts.podcast_lib.release init <EPISODE>`; otherwise fix the arguments. `refused: ... needs a human` means the user must run that command in a terminal (see `sib-intake`) |

## Asana: anchor-feed

When this step is done, tick its Asana release subtask (dry run first, then `--apply`):

```bash
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep<EPISODE>/release/anchor-feed            # dry run: runs the check, writes nothing
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep<EPISODE>/release/anchor-feed --apply
```

The tool completes the subtask only when its gates are complete in Asana and its own check passes, and writes an `Evidence:` line. On `refused:` relay the message verbatim; do not tick the subtask by hand. The check reads the plain Anchor RSS for the episode item. See `sib-asana-tracking`.

## Next step

`sib-site-deploy`
