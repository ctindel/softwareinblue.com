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

Runs `design/gen_sib_exports.py <N> <slug>` detached. Renders go to the gitignored `design/generated/Episode<NN>/` (not the tracked site tree). Done when `d2/thumbnail-youtube-1920x1080-blue.png`, `d2/podcast-cover-3000x3000-blue.png` and `w1/podcast-cover-3000x3000.png` exist there. Run `python3 design/preflight.py <N>` first if it fails; clip thumbnails are produced by `design/gen_clip_thumbnails.py` (see `podcast-postprocessing`).

File names in `d1/` end in `-red.png` and in `d2/` in `-blue.png` (all sizes); clip cards are blue only and end in `-blue.png`. Only the blue files are published, never red. A folder rendered before this naming must be re-rendered. D1/D2 and the clip quote cards carry **no red badge by default**. To add one to all of them (for example `NEW` or `EP 46`; printable ASCII, 1-12 characters) set `youtube.thumbnail_badge` in the episode metadata YAML before rendering (`docs/podcast-episode-metadata.md`); already published thumbnails are untouched until regenerated.

## Publish the site images

The site uses only two of the renders: `w1/podcast-cover-3000x3000.png` and `w1/profilepic-instagram-320x320.png`. They are copied into the tracked `hugosite/static/img/episode/Episode<NN>/w1/` by:

```bash
python3 podcast.py publish-site-assets <EPISODE> [--dry-run]
```

It is also the `publish_site_assets` release step, which runs after thumbnails and before the deploy. The `sync_assets` release step (the archive and Drive copy, see `podcast-postprocessing`) runs after both and nothing waits for it. Exit 0 when each file is `copied` or `unchanged`; `--dry-run` reports `would copy` and writes nothing. Exit 2 when a render is missing (the message names its path, for example the Episode46 profile picture until it is rendered) or a path is a link. A refusal writes nothing, so re-run after rendering.


## Picking clip card quotes

Quote cards are only as good as the quote. Choose and review the quote and its highlight with the rubric in section b2 "What makes a quote viral" of `.claude/skills/sib-viral-clips/SKILL.md`. `podcast quotes` already carries a condensed copy of it in the model prompt (`build_quote_prompt`); the validator limits (90 characters, 6-word highlight) are unchanged.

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
