---
name: sib-youtube-wait-public
description: SIB atomic step: check whether the episode's YouTube video is public and record its video id. Use when waiting for or checking YouTube processing of a release.
---

# sib-youtube-wait-public

All logic lives in `scripts/podcast_lib/release/`. This skill never reimplements it, never edits the metadata YAML or the state file by hand, and relays command output verbatim.

## Command

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --only youtube_wait_public --json
```

## What it does

The upload step (`sib-youtube-publish`) already records the video id in `links.youtube_full` after it verified the upload. This step waits until that video is public (oEmbed answers 200; a scheduled video becomes public at its time), and then stores the id as the `youtube_id` fact. If there is no recorded link, it looks for the exact episode title on the public channel feed instead. Times out after 6 hours. If the title on YouTube differs, the id has to be set by the user: `youtube_id` is a human-only key, so the user runs `python3 -m scripts.podcast_lib.release set <EPISODE> youtube_id=<ID>` in their own terminal, or mints a token there with `status <EPISODE> --token --for set:youtube_id` and gives it to this session (`SIB_CONFIRM_TOKEN=<token> ... set ...`). Do not try to set it yourself. If the upload step said `NOT verified` or `NOT recorded`, the video exists but was not recorded: the user checks YouTube Studio and sets the id as above.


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

`sib-site-deploy` (needs the Anchor feed too)
