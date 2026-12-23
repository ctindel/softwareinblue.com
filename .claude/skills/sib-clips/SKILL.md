---
name: sib-clips
description: SIB atomic step: bring the clip definitions of an episode from the clips sheet into the metadata YAML. Use when only the clips step of a release should run or be checked.
---

# sib-clips

All logic lives in `scripts/podcast_lib/release/`. This skill never reimplements it, never edits the metadata YAML or the state file by hand, and relays command output verbatim.

## Command

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --only clips --json
```

## What it does

Done when the metadata YAML has clips with timestamps. The command that reads the sheet belongs to the `podcast-postprocessing` skill and is not wired into the engine yet, so this step reports exit 4 until the YAML has clips; run that command, then run this again.


## Picking quotes

When a clip's text overlay or quote is chosen or reviewed, apply the rubric in section b2 "What makes a quote viral" of `.claude/skills/sib-viral-clips/SKILL.md` (about 20-35 characters, 45 at most on the card, self-contained, one claim, guest's own words).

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

`sib-social-drafts`
