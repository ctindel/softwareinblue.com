---
name: sib-site-deploy
description: SIB atomic step: write the episode page, commit and push the site content, trigger the Amplify build and wait for it (dry-run unless --go). Use when only the website deploy of a release should run.
---

# sib-site-deploy

All logic lives in `scripts/podcast_lib/release/`. This skill never reimplements it, never edits the metadata YAML or the state file by hand, and relays command output verbatim.

## Command

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --only episode_page --only site_deploy --only wait_amplify_build --json
```

## What it does

1. `episode_page`: renders `hugosite/content/episode/episode<N>.md` with the YouTube id (never overwrites a page with a different id).
2. `site_deploy`: commits only this episode's site files, refuses unless the current branch is `main`, local `main` is not behind `origin/main` (checked before committing), nothing else is unpushed, HEAD is the commit the release itself made and the push contains only this episode's site paths (never `.env`, credentials, `.pem` or state files), pushes, then adopts the Amplify auto-build of that commit or starts one with `aws amplify start-job`. The GitHub workflow and its webhook are not used. Needs the user's explicit yes, given by the user in a terminal (`go_*` answers are refused for an unattended session; see `sib-intake`). After a failed build the retry is `python3 -m scripts.podcast_lib.release retry <EPISODE> site_deploy --force`, which skips the failed build, also resets `wait_amplify_build` and `verify_podtrac_feed`, and needs a fresh yes (human only).
3. `wait_amplify_build`: polls the job until SUCCEED or FAILED (45 minute timeout).

It will not run before `wait_anchor_feed` is done: the build copies the Anchor feed into the Podtrac feed.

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

`sib-verify-podtrac-feed`
