---
name: sib-transcribe
description: SIB atomic step: transcribe one episode's master video through the release engine (idempotent, resumes a running transcribe). Use when only the transcript step of a release should run or be checked.
---

# sib-transcribe

All logic lives in `scripts/podcast_lib/release/`. This skill never reimplements it, never edits the metadata YAML or the state file by hand, and relays command output verbatim.

## Command

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --only transcribe --json
```

## What it does

Starts `podcast.py transcribe <episode folder>` detached, or reports on the run already in progress. Done when the latest run directory under `/tmp/sib/artifacts/Episode<N>/` has `transcript.json`. It never starts a second transcribe while another run directory is still being written.

Optional: `python3 -m scripts.podcast_lib.release set <EPISODE> transcribe_backend=mlx` picks the backend (default is the CLI default).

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

`sib-clips`
