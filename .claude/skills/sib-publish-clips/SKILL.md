---
name: sib-publish-clips
description: SIB sub-workflow: publish cut clips of an episode. YouTube (V Shorts and H videos) goes through the Studio browser driver with a custom thumbnail; LinkedIn company page, Facebook, Instagram and X go through Buffer, hosting the clip files on Drive. Use when the editor has delivered clip files and the user wants clips scheduled or posted.
---

# sib-publish-clips

Thin wrapper over the clip commands of `podcast.py` (see the `podcast-postprocessing` skill, "Phase B"). Clip publishing is **not tracked in the release state file yet**; say so when reporting.

**Two paths.** YouTube gets every clip, V and H, through the Studio driver (below), never through Buffer. Buffer is for the other channels only: LinkedIn company page, Facebook, Instagram and X. `publish-clip-youtube` (the Buffer YouTube path) is retired for new clips: do not run it, or the clip is posted twice.

## YouTube: Studio driver (this Mac only)

`python3 -m scripts.podcast_lib.youtube_studio ...`, with the dedicated profile `~/.config/sib-youtube/profile`. A human signs in once (`login`); the code never handles credentials. Two settings are needed, each either a line in `scripts/podcast_lib/.env` or an `export` in the shell: `SIB_YOUTUBE_CHANNEL=UC...` (the channel id, 24 characters; it is public, it is the id in the `Youtube:` link of every clip description, so it is not a secret) and `SIB_CLIP_ROOTS=/path/to/Software_in_Blue` (the folder that holds the `Episode<N>` clip folders; colon-separated if several; no default). A run without either is refused before any browser opens, and the message says how to set it. Every clip not yet on YouTube is scheduled, one episode's worth of clips per day, and every new clip is added when it is created.

1. See what is missing and when it would go (no browser, writes nothing):

```bash
python3 -m scripts.podcast_lib.youtube_studio plan --start YYYY-MM-DD [--first-time 09:00] [--spacing-minutes 15] [--episodes 42,43]
```

   It reads the `clip-manifests` branch, `~/.config/sib-youtube/clips-ledger.json` and `~/.config/sib-youtube/known-videos.json` (`{"E42/C14/V": "<video id>"}`, the videos that already exist; required, 0600 in a 0700 folder; `--allow-no-known` only if no clip is on the channel yet and for a private test of a clip that is not listed. Build it from the channel's Content list: the video id is the 11 characters in `/video/<ID>/edit`; a Short's id is also in `youtube.com/shorts/<ID>`. Create the folder with `mkdir -p -m 700 ~/.config/sib-youtube`, write the file, then `chmod 600 ~/.config/sib-youtube/known-videos.json`. A clip that exists as a Short is the V key, one that exists as a normal video is the H key. Every video already scheduled or public must be listed, or the real upload duplicates it). Every (episode, clip, V|H) is listed as `schedule`, `skip` (known or already in the ledger) or `blocked` (ledger `pending` or `unknown`: a human reconciles in Studio first). One day per episode, all its clips on that day from 09:00 Eastern, 15 minutes apart; an episode that does not fit in a day (at most 60 slots at 09:00 and 15 minutes) is refused, not wrapped. An episode that is partly scheduled keeps its day and times; slots in the past or under 30 minutes away are flagged `past`; non-existent or ambiguous Eastern times (DST) are refused.
2. Dry-run one video first and read it (title, description, file, thumbnail, schedule in Eastern and UTC; opens nothing):

```bash
python3 -m scripts.podcast_lib.youtube_studio upload-clip --episode 42 --clip 14 --orientation V \
  --thumbnail hugosite/static/img/episode/Episode42/Clip14/d2/short-tiktok-1080x1920-blue.png \
  --schedule 2026-12-28T09:00 --dry-run
```

   The thumbnail is the clip's d2 card: `short-tiktok-1080x1920-blue.png` for V, `thumbnail-youtube-1920x1080-blue.png` for H. Studio's own hover text for a Short: up to 2160x3840 (9:16), under 50 MB, JPG or PNG; the driver refuses anything else before opening a browser. The clip file is found by the manifest's file name under an approved clip root (`SIB_CLIP_ROOTS`, a colon-separated list set in your environment; there is no default, so unset means every clip file is refused) and must match the manifest's size and sha256.
3. Only after the user's yes, run it without `--dry-run` and with `--yes`. `--yes` is the explicit opt-in for a scheduled upload; no terminal is needed, so cron, scripts and agents can run it. Without `--yes` the command prints the plan and refuses (exit 2). At most `SIB_YT_MAX_UPLOADS_PER_DAY` (default 25) distinct clips are scheduled per UTC day, counted from the ledger; the next one is refused. Run long uploads under `caffeinate -i` (the command also starts one for itself). Add `--visibility private` (no `--schedule`) for a private test upload; it is titled `[TEST] ...` and never blocks the real clip. Add `--headed` for a watched run (do not click in the window).
4. `check-login` runs first: exit 75 means signed out, nothing is uploaded; tell the user to run `python3 -m scripts.podcast_lib.youtube_studio login`. The ledger entry is written `pending` before anything is clicked, the video id is recorded the moment it is read, and the saved video is read back (title, description, schedule or visibility, thumbnail) before the entry becomes `scheduled`.
5. Failure handling: nothing is retried. A failure before any file was given to the browser (login, the title lookup, the Create menu) uploaded nothing: the message says so and the ledger entry is released. A failure after the file was chosen leaves the entry `unknown` and the next run is refused. Tell the user to look in YouTube Studio Content for the video or draft, then, once it is reconciled, remove the entry with `python3 -m scripts.podcast_lib.youtube_studio ledger-forget --key E42/C14/V#test` (only `unknown` and `pending` entries can be forgotten; one that records a scheduled or private video is refused). A video with the same exact title already on the channel **in the clip's own tab** (V: Shorts tab, H: Videos tab), or a known video id, is refused. A clip's V Short and H video share a title and do not block each other. `--replace` overrides only the ledger entry: it never overrides `known-videos.json` or the title check. **A private draft left behind by a failed upload** (entry `unknown`, the video visible in Studio as a private draft): do not upload again. Run the same `upload-clip` command with `--resume-video-id <ID> --schedule ... --yes` (no `--visibility private`): it opens that video's edit page, checks the id, the exact title and that it is an unscheduled draft, saves the custom thumbnail if the draft does not have it yet (the failed run stopped before that step), checks the dialog says `Saved as private`, enters the schedule, compares what the dialog shows with the request, presses `Schedule`, reads the saved video back and sets the ledger entry to `scheduled` with the id. A failure leaves the entry `unknown` with the id; nothing is retried. Add `--dry-run` first to read the plan. `ledger-forget` still needs a person at a terminal and prints a loud warning for a `pending` entry, because an upload may be running.
6. **What was checked live (2026-12-22, read-only, headless, the driver's own profile).** The Content list's Videos tab (`/channel/<id>/videos/upload`) and Shorts tab (`/channel/<id>/videos/short`) load and are separate lists (a Short is not in the Videos tab). Each shows 30 rows per page (`Rows per page: 30`) and the paginator below the first screen: `Navigate to the first page`, `...previous page`, `...next page`, `...last page` (the first two disabled on page one). A row is `role=row` with 7 cells: the empty checkbox cell, then `<duration>\n<title>\n<description>`, notices, visibility, date, views, comments. The title lookup reads the title from that second line. Checked live 2026-12-23 (read only): the upload dialog opens on `Select files` only; a Short's edit page offers `Upload file`, `Auto-generated thumbnail N Select from video` and `Get suggestions` in its thumbnail section, and shows `Uploaded thumbnail` and `Options` once a custom thumbnail is set. Checked live 2026-12-23 (read only, on a private draft, nothing saved): the draft's `Edit draft` dialog has a Visibility tab with the Save or publish radios (**Public is selected by default**, and the button is `Publish`, which goes live at once) and a collapsed `Schedule` section behind `Click to expand`; there is no Schedule radio. Expanded, it shows the date picker button (`Dec 24, 2026`; a nested `Select date` dialog with an `Enter date` box), the time input (`12:00 AM`, narrow no-break space before AM/PM), `Time zone` and the note `Default set to local time zone (GMT-0500)`, and the button becomes `Schedule`. The driver types the date and time (select all, Backspace, type, Enter), reads date, time and the zone offset back, and presses only an exact `Schedule`. Not yet seen live: the confirmation after `Schedule` and the edit page's wording for a scheduled video (the read-back looks for `Scheduled` followed by the date and time); the first real schedule is that check.

## Steps

1. Check the clip files: `python3 -m scripts.podcast_lib.release intake <EPISODE> --scope clips --json`. The `clip_files` row names every missing file. Stop and tell the user if any is missing. A clip file is `SIB_E<N>_clip<I>V.<ext>` or `SIB_E<N>_clip<I>H.<ext>`, where `<ext>` is any video container. Buffer takes only mp4, mov, m4v, avi and webm; anything else must be transcoded first and is refused before any upload. Size is at most 1 GiB.
   - **Drive-only mode:** when there is no local file, the clip is taken from the file already in Drive under `Software_in_Blue/Episode<NN>`. The refusal names what is missing. Exactly one Drive file must match per variant.
2. Per clip, always dry-run first and show the output (it prints the exact payloads, the file names with sizes and md5 or Drive ids, and the Drive plan: folder and owner `ctindel@elastic.co`). (YouTube is not here: see the Studio driver above.) These are the Buffer channels:

```bash
python3 podcast.py publish-clip-socials <EPISODE> <CLIP> --publish-at <ISO> [--variants V,H]
python3 -m scripts.podcast_lib.drive_share plan <EPISODE> --clips <CLIP>
```

3. Only after the user's explicit yes for that clip **and** that the files becoming public on Drive is acceptable, run the same command with `--post`. A person at a terminal is required; this skill cannot pass that gate. The dry run prints a confirmation digest (8 hex digits) for the exact plan (text, time, file names, sizes, md5s). The person types that digest, not the episode number. A file that changed after the dry run changes the digest and is refused. Tell the user to run it in a normal terminal window.

## Top-up for unattended runs (Hermes)

Buffer's plan caps the scheduled posts per account (account b reports 10 on 2026-12-10; the code reads the live number, never a fixed one). When the plan is full, the clips that do not fit stay pending. Run the top-up on a schedule:

```bash
python3 podcast.py top-up-clip-socials <EPISODE> [--start YYYY-MM-DD] [--time HH:MM]          # dry run
python3 podcast.py top-up-clip-socials <EPISODE> [--start YYYY-MM-DD] [--time HH:MM] --post   # a person types the digest
```

- Reads each account live (`scheduled of cap, free`), fills the free slots in clip order, and leaves the rest pending on the Monday/Wednesday cadence. A full plan is not an error. A clip goes out on every channel together, or waits.
- Idempotent: recorded posts are never planned again; a post already in Buffer (same channel, text and time) is refused rather than duplicated.
- Asana due dates for the clip tasks (`ep<N>/clip<n>` and their subtasks) move to the new dates, old -> new in the dry run. Tasks in Scheduled or Posted, and completed ones, never move. Nothing is marked complete: a clip task closes only after its post is published and recorded.
- What to report to the owner after each run: the per-account line (`account b: N of 10 scheduled, F free`), each clip scheduled (with its planned time), each clip pending (with its planned time), each skipped platform and its reason, each Asana date that moved, and any `refused` or `failed` line verbatim. A `failed` line means something may exist on Buffer: stop and tell the owner; do not rerun with `--force` on your own.
- **Unattended (owner decision).** `--unattended --post` schedules with no typed digest, and fails closed: the whole run is refused if any check fails. Checks: the text is promoted (no `drafts_pending` in the YAML for the episode, the clip or the chapters); every Drive file is owned by this account; every file is named exactly `SIB_E<N>_clip<I><V|H>.<ext>`; no pending marker from an earlier run, whatever the `--channels` and `--variants` filters; no `--force`, no `--allow-foreign-owner`, no `--allow-fallback-account`; at most `--max-posts` posts per run (default 10, enough for one clip on every channel), in whole clips. A cap smaller than one clip is refused with a message and exit 2. A clip that breaks one platform's limit (or has an unconnected channel) is skipped for that platform only and still posts to the others. Any unknown outcome stops the run and leaves its marker for a person. Every post is appended to `~/.config/sib-buffer/unattended.jsonl` (0600; `SIB_UNATTENDED_LOG` overrides) and summarised: channel, account, time, file, text, Buffer id.
- Hermes runs the dry run first and reads it. It runs `--unattended --post` only on a schedule the owner set up, and reports the summary lines verbatim. Anything `refused`, `failed` or `unknown` goes to the owner, and nothing is retried on its own.
- Episode announcements (`publish-episode-socials`) have no unattended mode: they always need a person at a terminal.

## Things to know

- **Files stay public.** Sharing a clip makes it anyone-with-the-link for good. Nothing revokes it after posting. `drive_share unshare <FILE_ID>` is the only way back. It deletes the permission with the **same gws account that created it**, which the ledger records. A ledger entry without an account is refused, not guessed.
- **Account chain.** `SIB_DRIVE_GWS_CONFIGS` is a comma list of gws config dir names under `~/.config`, default `gws-gmail-ctindel,gws-elastic-ctindel`. The first account shares. The approval names it. A 403 from it stops the run unless the person passes `--allow-fallback-account`, which then tries the next account and prints which one did it.
- **Unshare.** `drive_share unshare <FILE_ID>` refuses while scheduled Buffer posts use the file, and when Buffer cannot be asked, unless `--i-know`. With no recorded permission id it removes each anyone-permission with the account that lists it. `drive_share sweep` lists ledger entries whose Buffer posts are all published (dry run; `--apply` unshares them).
- The YouTube Short is only a vertical or square V file of 3 minutes or less. Every H file is a regular video. A file over 15 minutes is refused.
- **Two Buffer accounts.** Account a (`CHAD_TINDEL_NET_BUFFER_API_KEY`) has the LinkedIn company page (its Buffer YouTube channel is no longer used for clips). The personal LinkedIn profile is never a clip target: clips go to the company page only, and a clip command refuses `--channels linkedin_profile`. Account b (`CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY`) has X and Instagram; Facebook is reported as "not connected" until it is added in Buffer. `publish-clip-socials` posts to all of them; `publish-clip-youtube` is retired (YouTube goes through the Studio driver above). Each account has its own plan cap and is run on its own: a refusal on one is reported and the other still runs. A failure with an unknown state (a post that may exist) stops the accounts after it, which are reported as not attempted.
- **Per-platform limits, checked before anything is shared.** A variant that breaks one platform's limit is skipped for that platform only, with the reason printed (for example `skipped X clip 1 V: 1300 s is over X's 1200 s limit`). Limits and their sources are in `scripts/podcast_lib/platform_limits.py`: X video 20 min and 512 MB (the default-account figure the cited page states; not re-confirmed offline, so the owner should check it), X text 280 weighted characters; Instagram Reel 3 s to 15 min, 300 MB, caption 2200 characters; Facebook Reel 3 to 90 s and 9:16; LinkedIn 3 s to 30 min. The X video aspect, Facebook file size and LinkedIn aspect were not confirmed in the docs and are not enforced.
- **Variants.** Each `--variants` entry is its own video post on each connected channel. X uses its short (`clip_twitter`) text; the rest use the long text. A horizontal (H) clip is not a Facebook Reel, so it is skipped there.
- Posts are recorded under `clips[].links.buffer`, one key per channel and variant (`linkedin_page_V`, and `b_x_V`, `b_instagram_H` for account b), each with its account. A post already recorded is skipped with a notice (`skipped ...: already recorded`), never posted twice, on either account. `--force` reruns after a run that may have created a post on one account; check Buffer for that account first. The other account is not posted again.
- Options: `--channels linkedin_page,x,instagram,facebook` narrows the channels, `--variants V` or `--variants H` narrows the variants, and `--variant V|H --privacy public` are the YouTube options.

## Checking a shared link

`probe` is read only. It fetches the first chunk of a direct URL and reports status, content-type, content-length and filename. It flags an HTML page (Drive's virus-scan interstitial) as a failure. Run it in your own terminal:

```bash
python3 -m scripts.podcast_lib.drive_share probe 'https://drive.usercontent.google.com/download?id=<FILE_ID>&export=download'
```

Only the `drive.usercontent.google.com` form is used. `drive.google.com/uc` returned HTML in testing.

## Exit codes

0 = posted/scheduled, or a dry run with every account readable. 2 = refused (nothing created; the message says why, including a missing person at the terminal; a dry run where an account cannot be read also exits 2). 1 = failed, or something was created on one account while another was refused or failed: relay the per-account lines (`account a: done`, `account b: failed`) verbatim and stop. Needs `CHAD_TINDEL_NET_BUFFER_API_KEY` (account a; `BUFFER_API_KEY` is a legacy fallback) and `CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY` (account b) in `scripts/podcast_lib/.env`, a gws config in the chain signed in (the gmail one by default), and the channels connected in Buffer.

## YouTube Shorts thumbnails (follow-ups, not implemented)

- V Shorts get their custom thumbnail from Studio's edit page (Details) after the video is saved: the driver clicks the one `Upload file` control, waits for `Uploaded thumbnail`, then Saves. Custom thumbnails need the channel to be verified or in the Partner Program, and Studio caps them per day: when it says `Daily custom thumbnail limit reached` the driver stops loud, the video exists without the thumbnail, and it must be set by hand or after the limit resets.
- Frame-0 hedge (follow-up): the Shorts feed may show the clip's first frame, not the custom thumbnail, so the clip's first frame should carry the thumbnail card. Not implemented here.

## Next step

None; repeat per clip on the user's schedule.
