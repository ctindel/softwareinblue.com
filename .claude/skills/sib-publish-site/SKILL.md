---
name: sib-publish-site
description: SIB sub-workflow: write the episode page, push, build the website on Amplify and verify the live Podtrac feed contains the new episode. Use only after the Anchor RSS has the episode, when the user wants the website updated.
---

# sib-publish-site

All logic lives in `scripts/podcast_lib/release/`. This skill never reimplements it, never edits the metadata YAML or the state file by hand, and relays command output verbatim.

Groups the atomic skills `sib-publish-transcript`, `sib-site-deploy`, `sib-verify-podtrac-feed`. Each can also be run alone.

## Steps

1. Run `sib-intake` for the episode (it asks only for what is still missing).
2. Run:

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --only publish-site --json
```

3. Act on the exit code (the table below; exit 1 has the `sync_assets` exception). On exit 3, run the same command again after `wake_in` seconds (under `/loop`: `ScheduleWakeup` with `delaySeconds = wake_in` and this skill as the prompt).
4. When the run ends (exit 0, 5 with nobody to answer, or 1 for a failure other than `sync_assets` alone), run `sib-retrospective`.

## Asana

Before the push, tick `guest-page` (it is refused earlier, while the Anchor gate is open) and `episode-page`; `site-deploy` is refused until both are complete:

```bash
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep<EPISODE>/release/guest-page --apply
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep<EPISODE>/release/episode-page --apply
```

After that, each atomic step's skill ticks its own subtask with `asana_tracking complete-step` (`sib-site-deploy`: site-deploy, amplify-build; `sib-verify-podtrac-feed`: podtrac-feed). Each tick runs its own check and refuses while a gate is open.

## Exit codes

| Exit | Meaning | What to do |
|------|---------|------------|
| 0 | done | report the printed lines; go to the next step |
| 3 | waiting / running; also a selected step queued behind a wait outside the selection, or another release command holds the lock (`wake_in` 60) | run the same command again after `wake_in` seconds |
| 5 | needs the user | run the `sib-intake` skill, then this command again |
| 4 | blocked (integration pending) | relay the printed message verbatim; stop |
| 1 | failed | **Exception: `sync_assets` alone.** When the only `failed` row is `sync_assets`, the site publish is not stopped: relay its message verbatim (it names the broken link), tell the user `python3 -m scripts.podcast_lib.release retry <EPISODE> sync_assets` once the link is fixed, then keep going. A waiting row -> run this command again after 300 s; `needs_user` not empty -> handle it as exit 5 does; nothing waiting and nothing needed -> run `sib-retrospective` and stop. Otherwise relay the printed message verbatim (it names the broken link); stop |
| 2 | no state file, bad arguments, or a refused `go` | read the printed message. Only if it says `No release state` run `python3 -m scripts.podcast_lib.release init <EPISODE>`; otherwise fix the arguments. `refused: ... needs a human` means the user must run that command in a terminal (see `sib-intake`) |

## Next step

`sib-verify-podtrac-feed`
