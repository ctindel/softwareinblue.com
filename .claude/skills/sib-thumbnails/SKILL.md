---
name: sib-thumbnails
description: SIB atomic step: generate the episode thumbnail and cover set (and clip thumbnails) for an episode. Use when only the thumbnails step of a release should run or be checked.
---

# sib-thumbnails

All logic lives in `scripts/podcast_lib/release/`. This skill never reimplements it, never edits the metadata YAML or the state file by hand, and relays command output verbatim.

## Command

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --only thumbnails --json
```

## What it does

Runs `design/gen_sib_exports.py <N> <slug>` detached. Done when `d1/thumbnail-youtube-1920x1080.png`, `d2/podcast-cover-3000x3000.png` and `w1/podcast-cover-3000x3000.png` exist under `hugosite/static/img/episode/Episode<NN>/`. Run `python3 design/preflight.py <N>` first if it fails; clip thumbnails are produced by `design/gen_clip_thumbnails.py` (see `podcast-postprocessing`).


## Exit codes

| Exit | Meaning | What to do |
|------|---------|------------|
| 0 | done | report the printed lines; go to the next step |
| 3 | waiting / running; also a selected step queued behind a wait outside the selection, or another release command holds the lock (`wake_in` 60) | run the same command again after `wake_in` seconds |
| 5 | needs the user | run the `sib-intake` skill, then this command again |
| 4 | blocked (integration pending) | relay the printed message verbatim; stop |
| 1 | failed | relay the printed message verbatim (it names the broken link); stop |
| 2 | no state file, bad arguments, or a refused `go` | read the printed message. Only if it says `No release state` run `python3 -m scripts.podcast_lib.release init <EPISODE>`; otherwise fix the arguments. `refused: ... needs a human` means the user must run that command in a terminal (see `sib-intake`) |

## Next step

`sib-guest-page`
