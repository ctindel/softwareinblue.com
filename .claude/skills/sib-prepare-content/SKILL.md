---
name: sib-prepare-content
description: SIB sub-workflow: prepare all content for an episode (transcribe, clips, social drafts, thumbnails, guest page) without publishing anything. Use when the user wants an episode made ready for release, or to resume content preparation.
---

# sib-prepare-content

All logic lives in `scripts/podcast_lib/release/`. This skill never reimplements it, never edits the metadata YAML or the state file by hand, and relays command output verbatim.

Groups the atomic skills `sib-transcribe`, `sib-clips`, `sib-social-drafts`, `sib-thumbnails`, `sib-guest-page`. Each can also be run alone.

## Steps

1. Run `sib-intake` for the episode (it asks only for what is still missing).
2. Run:

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --only prepare-content --json
```

3. Act on the exit code. On exit 3, run the same command again after `wake_in` seconds (under `/loop`: `ScheduleWakeup` with `delaySeconds = wake_in` and this skill as the prompt).
4. When the run ends (exit 0, 1, or 5 with nobody to answer), run `sib-retrospective`.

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

`sib-publish-episode`
