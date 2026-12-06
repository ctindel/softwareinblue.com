---
name: sib-social-drafts
description: SIB atomic step: produce LinkedIn and social post drafts for an episode and its clips. Use when only the social drafts step of a release should run or be checked.
---

# sib-social-drafts

All logic lives in `scripts/podcast_lib/release/`. This skill never reimplements it, never edits the metadata YAML or the state file by hand, and relays command output verbatim.

## Command

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --only social_drafts --json
```

## What it does

The drafting command belongs to the `podcast-postprocessing` skill and is not wired into the engine yet (exit 4). After the drafts exist, record it: `python3 -m scripts.podcast_lib.release mark <EPISODE> social_drafts --note "<where the drafts are>"`.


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

`sib-thumbnails`
