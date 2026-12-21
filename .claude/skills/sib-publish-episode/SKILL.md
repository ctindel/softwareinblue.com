---
name: sib-publish-episode
description: SIB sub-workflow: publish the episode to YouTube and Spotify for Creators and wait until the video is public and the Anchor RSS contains the episode. Use when content is ready and the user wants the episode published, not the website.
---

# sib-publish-episode

All logic lives in `scripts/podcast_lib/release/`. This skill never reimplements it, never edits the metadata YAML or the state file by hand, and relays command output verbatim.

Groups the atomic skills `sib-youtube-publish`, `sib-youtube-wait-public`, `sib-spotify-publish`, `sib-wait-anchor-feed`. Each can also be run alone.

## Mandatory: the DRAFT READY block

MANDATORY: whenever a draft is ready for the owner's click, the assistant MUST print the DRAFT READY block (the review URL, the checklist, what to click, and what happens next) and must not ask the owner to find the link. Copy the block from the command's output as it is. `publish-episode-youtube` prints it after a private upload or a private resume; the same text comes from `scripts/podcast_lib/publish_handoff.py`.

## Steps

1. Run `sib-intake` for the episode (it asks only for what is still missing).
2. Run:

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --only publish-episode --json
```

3. Act on the exit code. On exit 3, run the same command again after `wake_in` seconds (under `/loop`: `ScheduleWakeup` with `delaySeconds = wake_in` and this skill as the prompt).
4. When the run ends (exit 0, 1, or 5 with nobody to answer), run `sib-retrospective`.

## Episode announcement (Buffer, X and Instagram; Facebook once connected)

Not part of the release engine (no socials step exists there). Run by hand, after the site and the YouTube link exist:

```bash
python3 podcast.py publish-episode-socials <EPISODE> --publish-at <ISO> [--channels x,instagram,facebook]
```

- Dry run by default. It prints each account's channels and plan cap, the payloads, and every skipped platform. `--post` needs a person at a terminal who types the confirmation digest.
- Image and link only. The full episode video is never uploaded. The image is `https://softwareinblue.com/img/episode/default-social.jpg` and must already be live.
- Not announced, on purpose: YouTube (published separately) and LinkedIn. The owner schedules the full-episode LinkedIn posts by hand in LinkedIn (`sib-social` formats 4 and 5); a Buffer post would post the episode twice. Do not add LinkedIn here without the owner's decision on which path owns it.
- Refuses while the YouTube or Spotify link is unset in the metadata YAML. `--allow-missing-links` posts without the lines that hold a `<TBD>` placeholder; say so to the owner when using it.
- Instagram is skipped unless the image's aspect is between 4:5 and 1.91:1.
- No unattended mode: a person at a terminal approves it.
- Recorded under `episode.links.buffer` (`b_x_E`, `b_instagram_E`, `b_facebook_E`, each with its account). A rerun posts nothing twice.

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

`sib-publish-site`
