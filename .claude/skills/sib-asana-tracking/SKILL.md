---
name: sib-asana-tracking
description: SIB sub-workflow: track clip posts and full-episode releases in the Asana SIB project with python3 -m scripts.podcast_lib.asana_tracking (plan, apply, record-url, verify, status). Use when the user asks to plan, create, check or close out Asana tasks for Episode clips or a release, or to record a posted URL on its Asana subtask.
---

# sib-asana-tracking

All logic lives in `scripts/podcast_lib/asana_tracking.py` and `scripts/podcast_lib/asana_client.py`. This skill runs the commands, shows their output verbatim, and never edits Asana by any other route.

Every write command is a **dry run** unless `--apply` is given. Run the dry run first and show it to the user.

## Commands

Schedule flags are required for `plan` and `apply`. Nothing about the episode or the dates is hardcoded in the tool.

```bash
P="--episode 42 --clips 11-20 --start 2026-12-14 --skip-from 2026-12-17 --skip-to 2026-12-31 --release-episode 46"
python3 -m scripts.podcast_lib.asana_tracking plan $P                 # reads only: table, totals, exact first task JSON
python3 -m scripts.podcast_lib.asana_tracking apply $P               # dry run of the creates
python3 -m scripts.podcast_lib.asana_tracking apply $P --apply        # create tasks and subtasks (idempotent)
python3 -m scripts.podcast_lib.asana_tracking record-url --key ep42/clip11/yt-h --url https://youtu.be/XYZ          # dry run
python3 -m scripts.podcast_lib.asana_tracking record-url --key ep42/clip11/yt-h --url https://youtu.be/XYZ --apply
python3 -m scripts.podcast_lib.asana_tracking verify --key ep42/clip11 [--apply]   # or --all
python3 -m scripts.podcast_lib.asana_tracking status                  # open tasks and subtasks with due dates
```

`--time HH:MM` (America/New_York) defaults to 07:00 and is marked DEFAULT in the output and in each clip note ("default time, adjust before approving"). `--release-episode 0` omits the release task.

## Sections and what they mean

- **Episodes**: the full-episode release task.
- **Needs approval**: new clip tasks start here. They are not approved.
- **Scheduled**: the user has approved the clip. Maggie acts only on tasks here.
- **Posted**: set by `verify` only.

The user approves a clip by moving its parent task from Needs approval to Scheduled. `apply` never moves an existing task, except to place a parent that has no section at all.

## Rules

1. **Clip posts** are Mon and Wed from `--start`, skipping `--skip-from`..`--skip-to` inclusive. The VA sheet's posting dates are ignored; they are rescheduled.
2. **One parent per clip** ("Post Episode 42 clip 11"), due Eastern, created in Needs approval. Its notes carry the marker, the clip description and the exact post text from the VA sheet (column I). Subtasks: make the H and V files world-readable in Drive; four LinkedIn posts (company page and personal profile, horizontal and vertical); two YouTube items (horizontal video, and vertical video, which is a Short only if 3 minutes or under); and a final verify subtask.
3. **Full-episode release task** ("Release Episode 46 | Jenny White"), in Episodes. Its subtasks mirror the release steps through YouTube and Spotify only. There are no episode-announcement or social subtasks. Notes give the Spotify publish time and, when set, the YouTube publish time.
4. **Identity** is the marker `[sib-key: <key>]` on the **first line** of the notes. Asana's search API is not used (free plan). `apply` lists the project and each parent's subtasks, then matches markers. Two tasks with one marker stop the run.
5. **Frozen tasks.** `apply` never modifies a parent that is in Scheduled or Posted, or that is completed, and never modifies its subtasks. Those rows print as "approved or completed (not touched)". It also never creates a subtask under such a parent. A completed subtask is never modified either.
6. **Checkpoint.** On a run that creates a parent, apply GETs that parent and its first subtask after creation and prints the evidence. It stops on any mismatch: section, due instant, marker, parent link, or a completed parent. It runs only for a parent created in this run.
7. **Notes.** Apply keeps every `URL:` line and exactly one `<sib-manifest v1>` block that the Mac wrote. Two manifest blocks are refused. Comparisons normalize trailing whitespace and line endings, so Asana's round trip is not a change.
8. **Sheet text is checked.** A VA cell containing `<sib-manifest`, `</sib-manifest>`, a line starting `URL:`, or a line starting `[sib-key:` is refused. It is never copied into Asana.
9. **Times.** A local wall time that does not exist (spring-forward gap) or happens twice (fall-back overlap) in America/New_York is refused. Asana timestamps must be ISO 8601 with Z or an offset; digits-only strings are refused.
10. **Stale inputs are refused.** `--start` and every computed clip date must be today or later.
11. **URL recording is required.** Whenever a post or video URL is obtained, record it on its matching subtask with `record-url`. That writes a `URL: <https url>` line and completes the subtask. The host must match the subtask: LinkedIn for LinkedIn subtasks, YouTube (youtube.com or youtu.be) for YouTube, drive.google.com for the Drive subtask, and open.spotify.com for the Spotify step. Other hosts are refused. A parent or a non-post subtask takes no URL.
12. **Only `verify` completes a parent and moves it to Posted.** `verify` refuses, with no writes, unless every other subtask is complete and every URL-bearing subtask has a URL whose host matches its platform. A mismatch is reported as "fails validation". It then completes the verify subtask, then the parent, then moves the parent to Posted. A dry run prints exactly what it would complete.
13. The PAT is read in-process from `scripts/podcast_lib/.env` (`ASANA_PAT`). Never print it, put it in argv or a subprocess environment, or copy it into a snapshot.

## Write log

Every write attempt and its result is appended to `~/.config/sib-asana/writes.jsonl` (0600, directory 0700). Each record holds the method, path (gids only), marker key, field names and HTTP status. It holds no bodies, notes or tokens.

## Failure handling

- A 429 or a 4xx on a write is reported and not retried. A timeout, dropped connection, 5xx, or a 2xx whose body cannot be parsed is reported as an outcome that is unknown ("may or may not have been applied"). Nothing is retried. Re-run `plan` (reads only) and then `apply --apply`; `apply` finds existing tasks by marker before it creates anything.
- A checkpoint mismatch stops the run after the first parent and subtask. Report it verbatim.
- Refusals name the missing or wrong item. Relay them to the user, and do not work around them.

## Exit codes

- 0: success, or a dry run.
- 1: refused, a checkpoint mismatch, or an Asana error. Messages go to stderr, except verify, which prints to stdout.
- 2: a usage error, such as a missing required schedule flag.
