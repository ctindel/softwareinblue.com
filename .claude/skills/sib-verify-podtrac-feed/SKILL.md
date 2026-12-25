---
name: sib-verify-podtrac-feed
description: SIB atomic step: verify that the live Podtrac feed on softwareinblue.com contains the new episode with a Podtrac enclosure, and name the broken link if not. Use after a site deploy or whenever the public feed looks wrong.
---

# sib-verify-podtrac-feed

All logic lives in `scripts/podcast_lib/release/`. This skill never reimplements it, never edits the metadata YAML or the state file by hand, and relays command output verbatim.

## Command

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --only verify_podtrac_feed --json
```

## What it does

Compares `https://www.softwareinblue.com/anchor_podtrac_rss.xml` with the Anchor feed: item count is baseline + 1, the new episode's title matches, its enclosure is a `dts.podtrac.com` redirect, and (when `publish_transcript` ran) it carries the `<podcast:transcript>` tag for the published .vtt and that URL answers 200. Re-checks for 15 minutes after the build (CloudFront). On failure the message starts with the broken link: `Spotify publish`, `Anchor feed`, `Amplify build` or `xsltproc`.


## Exit codes

| Exit | Meaning | What to do |
|------|---------|------------|
| 0 | done | report the printed lines; go to the next step |
| 3 | waiting / running; also a selected step queued behind a wait outside the selection, or another release command holds the lock (`wake_in` 60) | run the same command again after `wake_in` seconds |
| 5 | needs the user | run the `sib-intake` skill, then this command again |
| 4 | blocked (integration pending) | relay the printed message verbatim; stop |
| 1 | failed | relay the printed message verbatim (it names the broken link); stop |
| 2 | no state file, bad arguments, or a refused `go` | read the printed message. Only if it says `No release state` run `python3 -m scripts.podcast_lib.release init <EPISODE>`; otherwise fix the arguments. `refused: ... needs a human` means the user must run that command in a terminal (see `sib-intake`) |

## Asana: podtrac-feed

When this step is done, tick its Asana release subtask (dry run first, then `--apply`):

```bash
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep<EPISODE>/release/podtrac-feed            # dry run: runs the check, writes nothing
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep<EPISODE>/release/podtrac-feed --apply
```

The tool completes the subtask only when its gates are complete in Asana and its own check passes, and writes an `Evidence:` line. On `refused:` relay the message verbatim; do not tick the subtask by hand. The check needs the public Podtrac feed item with a dts.podtrac.com enclosure. See `sib-asana-tracking`.

## Next step

`sib-retrospective`
