---
name: sib-asana-tracking
description: SIB sub-workflow: track clip posts and full-episode releases in the Asana SIB project with python3 -m scripts.podcast_lib.asana_tracking (plan, apply, record-url, complete-step, verify, status). Use when the user asks to plan, create, check or close out Asana tasks for Episode clips or a release, or to record a posted URL on its Asana subtask.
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
# existing clips missing yt-h / yt-v / yt-verify: adds ONLY those (yt-v needs --episode N) (dry run unless --apply); never updates a parent, date, note or section
python3 -m scripts.podcast_lib.asana_tracking apply --only-missing-subtasks yt-h,yt-v,yt-verify [--episode 42 --clips 11-20] [--apply]
python3 -m scripts.podcast_lib.asana_tracking record-url --key ep42/clip11/yt-h --url https://youtu.be/XYZ          # dry run
python3 -m scripts.podcast_lib.asana_tracking record-url --key ep42/clip11/yt-h --url https://youtu.be/XYZ --apply
python3 -m scripts.podcast_lib.asana_tracking verify --key ep42/clip11 [--apply]   # or --all
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep46/release/anchor-feed [--apply]   # machine-checked tick
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep46/release/linkedin-text --approved-by owner [--apply]
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep46/release/transcribe --legacy-obsolete [--apply]
python3 -m scripts.podcast_lib.asana_tracking status                  # open tasks and subtasks with due dates
```

### schedule-clips (every clip, every platform, one clip per weekday)

```bash
python3 -m scripts.podcast_lib.asana_tracking schedule-clips --start 2026-12-18 --keep-dates 42:11-20            # dry run
python3 -m scripts.podcast_lib.asana_tracking schedule-clips --start 2026-12-18 --keep-dates 42:11-20 --apply
```

Reads the NAS inventory CSV, the `Episode<N>/short/manifest.csv` files (the `_90s` / `_140s` cuts), the VA sheet (all three tabs) and Buffer's post history (read-only, both accounts). Per clip it reuses the one parent task (never a second), creates the missing subtasks and writes the POSTING INFO notes Maggie reads. Everything stays in Needs approval; Scheduled and Posted tasks are never touched. Dates: Mon-Fri from `--start`, oldest episode and clip first, no US federal holiday, `--keep-dates EP:FROM-TO` clips keep their due date and their day is not reused. `--last-episodes 33,34` schedules those episodes after every other clip (so after the current last date); `--reslot 30:3` moves one clip (never an approved one) to the next free weekday after its own date, the others flow around it. Time of day is the 07:00 DEFAULT.

- Subtasks: `drive` (media on the public host), `yt-v`, `li-co-v` (company page only), `x-v`, `ig-v`, `fb-v`, `verify`, then `yt-verify` last (when the clip has a YouTube subtask). A platform where the clip is already posted gets none (the notes say where the evidence is). Where the record is missing the subtask is created and says `VERIFY NOT ALREADY POSTED BEFORE POSTING`, and its POSTING INFO status says "check Studio first" so the planner hands it to the owner.
- Files: YouTube / LinkedIn / Instagram the full V clip; X the `_140s` cut, else `_90s`, else the full clip if 140 s or less; Facebook the `_90s` cut, else the full clip if 90 s or less. A platform with no fitting file gets no subtask; the notes say why.
- A task that already has its own YouTube / LinkedIn subtasks or sections (E42 clips 11-20) keeps them; only X, Instagram and Facebook are added.
- `verify` for a V-only clip requires the subtasks that exist; a legacy task (one with `yt-h`, `li-co-h` or `li-me-*`) still requires the whole legacy set.
- Writes are paced (about 0.55 s each) to stay under Asana's free-plan rate limit; a 429 is never retried, so rerun (idempotent).

`--time HH:MM` (America/New_York) defaults to 07:00 and is marked DEFAULT in the output and in each clip note ("default time, adjust before approving"). `--release-episode 0` omits the release task. `--release-date YYYY-MM-DD` (with optional `--release-time HH:MM`, default 07:00 marked DEFAULT in the release notes) sets the release day for an episode that has no release state or metadata yet; the task is then named "Release Episode N | Guest TBD" until the metadata exists, and the next `apply` renames it. With a release state, `--release-date` alone is checked against the day of its `publish_at` and the state's time is used (not marked DEFAULT); with `--release-time` the full instant is compared. A contradiction, or a past date, is refused.

## Release order

The release task's subtasks, in this order (key `ep<N>/release/<slug>`):

| # | slug | Done when | Who |
|---|------|-----------|-----|
| 1 | `youtube-public` | video public, youtube.com / youtu.be URL recorded | HUMAN publishes; Maggie may check and record the URL |
| 2 | `spotify` | episode published, open.spotify.com URL recorded | HUMAN publishes; Maggie may record the URL |
| 3 | `anchor-feed` | the PLAIN `https://anchor.fm/s/554c0a2c/podcast/rss` (exactly what `amplify.yml` curls; a cache-busted fetch can be minutes ahead) has the item. **Gate: nothing below starts before this is complete.** | Maggie or automation |
| 4 | `guest-page` | new guest only: guest page plus `hugosite/static/img/guest/<firstlast>.jpg`, a real JPEG (convert a PNG, never rename). Returning guest: complete with a comment. | Maggie or automation |
| 5 | `episode-page` | page written; local Hugo 0.161.1 build; on `hugo server`: `/<N>` redirects to the page, text correct, guest links work, right YouTube id, episode image loads; local server stopped | Maggie or automation |
| 6 | `site-deploy` | committed and pushed to main, only after 1, 2, 3, 4 and 5 (a returning guest closes 4 with a comment) | Maggie or automation |
| 7 | `amplify-build` | Amplify build done; step 5 checks repeated on softwareinblue.com | Maggie or automation |
| 8 | `podtrac-feed` | `https://softwareinblue.com/anchor_podtrac_rss.xml` has the item with a dts.podtrac.com enclosure (the feed Apple Podcasts and every player reads) | Maggie or automation |
| 9 | `linkedin-text` | `episodes/EpisodeNN/LINKEDIN-POST-TEXT.md` committed in the carousel-file layout (see Episode46) and approved | HUMAN approves; Maggie drafts and checks it in |
| 10 | `linkedin-post` | post live, linkedin.com URL recorded | Maggie only with the approved text, else HUMAN |
| 11 | `verify` | `verify --key ep<N>/release --apply` passes | Maggie runs verify |

Every subtask from 4 on requires 1, 2 and 3 (the owner's rule: YouTube public, Spotify published and the Anchor RSS carrying the episode before any Hugo work, push or announcement); 6 also requires 4 and 5, 7 requires 6, 8 requires 7, 10 requires 6, 7, 8 and 9 (announce only after the public Podtrac feed has the episode); 11 requires 1 to 10. `record-url` enforces the gates of the URL subtasks; `verify` needs every subtask complete, which covers the gates but not the order. Non-URL subtasks (3 to 9) are completed with `complete-step`, which enforces the same gates and runs a machine check.

## complete-step (machine-checked ticks)

`complete-step --key ep<N>/release/<step>` completes release steps 3 to 9. It refuses, and writes nothing, in each of these cases:

- the key is a clip subtask, a parent, a URL step (use `record-url`) or `verify`;
- the release parent is frozen;
- a subtask in `Requires complete first:` is open;
- its own check fails.

When the check passes, it appends one `Evidence:` line and completes the subtask in a single write. Without `--apply` it runs the check and prints what it would write. `apply` keeps `Evidence:` lines.

| Step | Check (git facts after `git fetch origin main`) |
|------|------|
| `anchor-feed` | the plain Anchor RSS has an item with `itunes:episode` N (or a title starting `Episode N` / `#N`) |
| `guest-page` | working tree: `hugosite/content/guest/<slug>.md` and `hugosite/static/img/guest/<slug>.jpg` with JPEG magic bytes. A returning guest (in another episode page's `guests`) passes as "returning guest" |
| `episode-page` | working tree: `hugosite/content/episode/episode<N>.md` with `youtube = "<metadata id>"` and the `/<N>` alias |
| `site-deploy` | origin/main: the same page and guest checks; evidence names the last commit of the page |
| `amplify-build` | `https://softwareinblue.com/episode<N>/` returns 200 and embeds the YouTube id; `/<N>/` redirects to it (HTTP or the Hugo alias refresh) |
| `podtrac-feed` | the public Podtrac feed item for N has a `dts.podtrac.com` enclosure |
| `linkedin-text` | `episodes/Episode<N>/LINKEDIN-POST-TEXT.md` on origin/main, and `--approved-by owner` (approval is not machine-checkable; pass it only after the owner approved) |

Steps 4 and 5 are checked in the working tree because `site-deploy` requires them before the push. The local Hugo build and `hugo server` checks of step 5 are not machine-checked; the skill doing step 5 runs them first. `--legacy-obsolete` closes a subtask of the old template (transcribe, clips, social-drafts, thumbnails, youtube-publish, site-images, live-page, sync-assets) on a release task, with evidence "superseded by the 11-step release order". It refuses current steps and clip tasks.

## Sections and what they mean

- **Episodes**: the full-episode release task.
- **Needs approval**: new clip tasks start here. They are not approved.
- **Scheduled**: the user has approved the clip. Maggie acts only on tasks here.
- **Posted**: set by `verify` only.

The user approves a clip by moving its parent task from Needs approval to Scheduled. `apply` never moves an existing task, except to place a parent that has no section at all.

## Rules

1. **Clip posts** are Mon and Wed from `--start`, skipping `--skip-from`..`--skip-to` inclusive. The VA sheet's posting dates are ignored; they are rescheduled.
2. **One parent per clip** ("Post Episode 42 clip 11"), due Eastern, created in Needs approval. Its notes carry the marker, the clip description and the exact post text from the VA sheet (column I). Subtasks: make the H and V files world-readable in Drive; two LinkedIn company page posts (horizontal and vertical; never the personal profile); two YouTube items (horizontal video, and vertical video, which is a Short only if 3 minutes or under); one vertical post each on X, Instagram and Facebook; and a final verify subtask. `verify` requires the X, Instagram and Facebook subtasks only when they exist (and prints which are absent); leftover personal-profile subtasks are ignored.
3. **Full-episode release task** ("Release Episode 46 | Jenny White"), in Episodes. Its 11 subtasks are the release order below, numbered in their names. Each subtask's notes hold the marker, `Done when:`, `Who:` (HUMAN, or Maggie or automation) and, where it applies, `Requires complete first:` with the keys that gate it. Parent notes give the Spotify publish time and, when set, the YouTube publish time. A release task made with the older template keeps its extra engine-step subtasks (transcribe, clips, social-drafts, thumbnails, youtube-publish, site-images, live-page, sync-assets): `apply` adds the missing subtasks (unless the parent is frozen) and never touches the old ones, and `verify` does not require them.
4. **Identity** is the marker `[sib-key: <key>]` on the **first line** of the notes. Asana's search API is not used (free plan). `apply` lists the project and each parent's subtasks, then matches markers. Two tasks with one marker stop the run.
5. **Frozen tasks.** `apply` never modifies a parent that is in Scheduled or Posted, or that is completed, and never modifies its subtasks. Those rows print as "approved or completed (not touched)". It also never creates a subtask under such a parent. A completed subtask is never modified either.
6. **Checkpoint.** On a run that creates a parent, apply GETs that parent and its first subtask after creation and prints the evidence. It stops on any mismatch: section, due instant, marker, parent link, or a completed parent. It runs only for a parent created in this run.
7. **Notes.** Apply keeps every `URL:` line, every block from `=== POSTING INFO` to `=== END POSTING INFO ===` (a half block is refused) and exactly one `<sib-manifest v1>` block that the Mac wrote. Two manifest blocks are refused. Comparisons normalize trailing whitespace and line endings, so Asana's round trip is not a change.
8. **Sheet text is checked.** A VA cell containing `<sib-manifest`, `</sib-manifest>`, a line starting `URL:`, or a line starting `[sib-key:` is refused. It is never copied into Asana.
9. **Times.** A local wall time that does not exist (spring-forward gap) or happens twice (fall-back overlap) in America/New_York is refused. Asana timestamps must be ISO 8601 with Z or an offset; digits-only strings are refused.
10. **Stale inputs are refused.** `--start` and every computed clip date must be today or later.
11. **URL recording is required.** Whenever a post or video URL is obtained, record it on its matching subtask with `record-url`. That writes a `URL: <https url>` line and completes the subtask, except for a YouTube clip that is only scheduled: use `--no-complete` (the `Scheduled:` line goes in with `--note`); the subtask is completed by `verify-public` once the video is public. The host must match the subtask: LinkedIn for LinkedIn subtasks, YouTube (youtube.com or youtu.be) for YouTube, drive.google.com for the Drive subtask, and open.spotify.com for the Spotify step (release: YouTube, Spotify and the LinkedIn post). Other hosts are refused. A parent or a non-post subtask takes no URL. `record-url` also refuses, with no write, while any subtask in the target's `Requires complete first:` list is open (for example the LinkedIn post before the Anchor gate and the approved text).
12. **Only `verify` completes a parent and moves it to Posted.** `verify` refuses, with no writes, unless every other subtask (a clip's `yt-v` / `yt-h` and its final `yt-verify` included) is complete and every URL-bearing subtask has a URL whose host matches its platform. A mismatch is reported as "fails validation". It then completes the verify subtask, then the parent, then moves the parent to Posted. A dry run prints exactly what it would complete.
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

## Clip tasks from the clip manifest

Finished clips also get their tasks from `python3 -m scripts.podcast_lib.clip_manifest reconcile [--apply]` (skill `sib-clip-manifest`): same keys and subtasks, create only, no VA sheet. Do not then run `apply` from the sheet over the same clips: it would rewrite the notes of tasks still in Needs approval.

## Clip due dates moved by the top-up

`top-up-clip-socials` moves due dates through `asana_tracking.plan_due_moves` and `execute`, for clip tasks only (`ep<N>/clip<n>` and `ep<N>/clip<n>/<subtask>`). Rules, each enforced in code:
- A task in Scheduled or Posted, or completed, is never moved. Those are approved or done: changing their date is the owner's call.
- A key with no task in Asana is reported, never created. Creating clip tasks stays the tracking plan's job.
- The top-up never sets `completed`. A clip task closes only through the existing `record-url` / `complete-step` path, and only once a person has confirmed the post is published with its link. Nothing in the top-up checks Buffer's `sent` status; that check is still manual.
- Dry run shows old -> new for every move; `--post` applies them after the Buffer posts.

## YouTube clips: scheduled is not done, public is

`youtube_studio upload-clip` (and its `--resume-video-id` schedule) calls `record_url(..., complete=False)` for `ep<N>/clip<n>/yt-v` (or `yt-h`): it writes `URL: https://www.youtube.com/watch?v=<id>` and `Scheduled: <ISO 8601 with offset>` (a new value REPLACES the old `Scheduled:` line) and leaves the subtask OPEN (CLI: `record-url --no-complete --note "Scheduled: ..."`; a `--note` is one plain line, a `Scheduled:` note must be exactly that format, and anything that looks like `URL:`, `Evidence:`, `ALERT:`, `[sib-` or manifest markup is refused). Every clip with a YouTube subtask has BOTH `yt-v` and `yt-h` and the final subtask `ep<N>/clip<n>/yt-verify` ("Verify YouTube clip for E<N> clip <n> is public"), made by `apply` and `schedule-clips` and added by `apply` to existing parents (`yt-h`, `yt-verify` and, only with `--only-missing-subtasks yt-v --episode N`, `yt-v` are the only subtasks `apply` may add under a parent in Scheduled; `yt-h` and `yt-verify` only when it already has a YouTube subtask, `yt-v` also when it has none; a completed or Posted parent gets nothing). For clips that already exist use `asana_tracking apply --only-missing-subtasks yt-h,yt-verify [--episode N --clips A-B] [--apply]` instead of the full `apply`: only the slugs yt-h, yt-v and yt-verify are accepted (yt-v only with `--episode N`); it creates them under open (not completed, not Posted) clip parents that already have a YouTube subtask (yt-v alone also goes under a parent that has none, because it starts the set), with the schedule-clips names and notes and the due date of the clip's `yt-v` (else the parent's), lists every `CREATE <key> under <parent>`, is a dry run unless `--apply`, updates and deletes nothing, and a second run does nothing. New subtasks are appended at the end of the parent's list (yt-h, then yt-verify last unless one already existed). `youtube_studio verify-public [--apply]` (and Maggie's daily sweep, same conventions) completes a YouTube subtask when the video is public by an anonymous oEmbed check (a clean 200 = public, which also includes UNLISTED videos; 401/403/404 = not publicly embeddable or visible, which may be private, scheduled, embedding off or age-restricted; anything else unknown, never completes; not completed while its `Scheduled:` time is in the future), and `yt-verify` only when BOTH exist and were found public, never on the strength of a subtask already completed by hand. A completed subtask with a URL that is public in this run counts as found public without a `Scheduled:` line (hand-backfilled clips can close `yt-verify`); an open public one with no `Scheduled:` line stays `UNKNOWN:`. A video overdue past the grace gets an `ALERT:` note line here (Maggie leaves a `[sib-overdue]` comment: two channels, both idempotent). `Scheduled:` and `ALERT:` lines are kept by `apply` like `URL:` and `Evidence:` lines. `verify` refuses to complete or move a parent to Posted while `yt-v`, `yt-h` or `yt-verify` is open or missing. A parent that is already Posted or completed is history: `verify` does not require `yt-h` / `yt-verify` of it and `apply` adds nothing to it. A `--note` may not contain any character `str.splitlines` splits on (not only newline). A failed Asana write never fails the upload: `youtube_studio reconcile [--apply]` writes the rest. See `sib-publish-clips`.
