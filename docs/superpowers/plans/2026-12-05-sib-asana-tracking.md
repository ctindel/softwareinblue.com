# SIB Asana Tracking Plan

Date: 2026-12-05. Status: proposal. Discovery was read-only: no Asana write was made, no repo file was changed except this document. No secrets appear here. The PAT was read inside Python only and is not in any output.

Related: `docs/superpowers/plans/2026-12-05-sib-release-automation.md` (release engine, state file, 14 steps).

## 0. Summary

- Asana is on the **free plan**. Custom fields are not available: `GET /workspaces/{ws}/custom_fields` and `GET /projects/{sib}/custom_field_settings` both return HTTP 402 "Custom Field Settings are not available for free users." The design must not depend on custom fields unless the user upgrades.
- The SIB project is empty: 0 tasks, 0 subtasks, one default section ("Untitled section"), no tags in the workspace, one member (the PAT user, full_write, owner).
- The VA sheet's 2026 tab has **12 rows dated on or after 2026-12-05**: 10 clip rows for Episode 42 (Tanya Bragin) and 2 "HOLD FOR EPISODE nn" full-episode placeholders. **None of the 12 has a YouTube Clip Link, TikTok URL, LinkedIn URL, or YouTube URL.** Their clip descriptions and text exist.
- The VA's 2026 workflow looks different from 2024–2025: a single text column is shared across YouTube, TikTok, and LinkedIn; Twitter text stopped after 2025-08-12; and the TikTok, LinkedIn, and YouTube URL columns have not been filled in 2026 at all. Only the Joanna YouTube Clip Link is still maintained.
- Our own pipeline can also publish clips through **Buffer** (`buffer_client.py`). (Postiz was removed from the repo and is no longer a publishing path; full episodes get no announcement post.) So double-posting exposure comes from two directions: the VA's native scheduling and our own scheduler.
- Recommendation: a free-tier design with sections for status, tags for platform, a marker in task notes for the idempotency key, and no custom fields. Import the 12 VA rows as **"Needs verification"**, not "Scheduled", until the user confirms the native schedules.

## 1. Asana findings (raw)

### 1.1 Account and PAT

| Check | Result |
|---|---|
| `GET /users/me` | 200. One workspace: "My workspace", gid `1214822446712280`. |
| Rate-limit headers | None on the responses we received. Remaining quota is unknown. Asana documents a free-tier limit of about 150 requests per minute as I recall; not verified here. This session made about 10 GET requests in total. |
| PAT scope | Asana PATs carry no scope list; they act as the user with that user's permissions. Reads on project, sections, tasks, members, and workspace custom fields succeeded (the last returned 402 because of plan). Writes were **not tested** (out of scope for discovery). |
| Tags in workspace | `GET /workspaces/{ws}/tags`: 200, zero tags. |

### 1.2 Project SIB (gid `1221196209514380`)

| Item | Value |
|---|---|
| Created | 2026-12-05 (today, UTC) |
| Owner / sole member | The PAT user, `full_write` |
| Visibility | Not public |
| Default view | list |
| Sections | 1: "Untitled section" (gid `1221196209514381`) |
| Tasks | 0 (so no subtasks, notes, assignees, due dates, or completion state exist to report) |
| Other people | None. No VA in the project. |

Conclusion: nothing is in the project yet, and nobody else made anything in it. The project is a clean slate.

### 1.3 Custom fields

- Workspace custom fields: **not readable** (402, free plan). Creating them would be expected to fail the same way (not tested).
- Project custom field settings: **not readable** (402).
- Consequence: no status enum, no platform enum, no date field, and no external-key field unless the plan is upgraded.

## 2. VA spreadsheet findings (raw)

Spreadsheet id `1A5mXoXKfxlliQhq_H0cU3YRJDUigS-Blwi_XIobCM2M`, read with the Gmail OAuth config (read-only). Tabs and dated data rows:

| Tab | Data rows | Notes |
|---|---|---|
| 2024 | 24 (all past) | TikTok, LinkedIn, YouTube, and Spotify URLs filled; Twitter filled on 23 rows |
| 2025 | 58 (all past) | Twitter filled through 2025-08-12; TikTok URL empty; LinkedIn URL filled through 2025-09-02 |
| 2026 | 63: 51 past, 12 future | Only YouTube Clip Link (Joanna) and Full Episode links / Spotify on full-episode rows |
| Episode Metadata | 47 episodes (0–45, plus 23.5) | Title, guests, duration, YouTube ID, description, tags, categories, aliases, quote |

Header (identical on the three post tabs): `Episode`, `Clip`, `Posting Date`, `Full YouTube Episode Link`, `Guest Name`, `Guest Title and Company`, `YouTube Clip Link (Joanna Adds)`, `Clip Description`, `YouTube / TikTok / LinkedIn Text`, `Twitter Text`, `Tiktok URL`, `LinkedIn Post URL`, `YouTube URL`, `Spotify`, `NOTES`.

### 2.1 Row model the VA evidently uses

- **One row = one (episode, clip or "Full Episode", posting date).** Clip rows are numbered per episode (`clip 1` … `clip N`). Full-episode rows use `Clip = "Full Episode"`.
- **One text serves three platforms.** `YouTube / TikTok / LinkedIn Text` is one ~700–1,100 character block, and 50 of the 63 dated 2026 rows (the 10 future clip rows included) begin with the clip template "In this short clip, {guest}, {title}, joins Chad Tindel and Steve Mayzak to discuss …". It matches `clip_long` in `episodes/Episode46/SIB_E46_metadata.yaml`. So the VA posts the same text to YouTube, TikTok, and LinkedIn.
- **Twitter** text: 23 rows in 2024, 27 in 2025 (last filled 2025-08-12, ep 35 clip 8), zero in 2026. Twitter/X appears to be dropped.
- **Clip Description** is a short phrase that fills `{clip_description}`.
- **Placeholders:** 9 rows in 2026 carry `HOLD FOR EPISODE nn` text (nn = 46–53) in place of copy. These pre-book slots for upcoming full episodes.
- **Posting time-of-day is not recorded** anywhere in the sheet. Dates only.
- **URL columns:** in 2026, `Tiktok URL`, `LinkedIn Post URL`, and `YouTube URL` are empty on all 51 past rows. `YouTube Clip Link (Joanna Adds)` is filled on every real 2026 clip row before 2026-12-05 except ep 39 clip 1 (row 3). Spotify is filled only on past full-episode rows (rows 8, 12, 19).

### 2.2 Cadence (posting dates in all three post tabs, 145 dated rows)

- Weekday counts: Tue 80, Mon 44, Wed 16, Thu 5. No Fri, Sat, or Sun.
- 2026 only: Tue 43, Mon 12, Wed 8.
- Most consecutive gaps are 7 days (80 pairs). Mon/Wed pairs (2 days apart) also occur (20 pairs).
- Dates in the 12 future rows: Mon 12/07, Wed 12/09, Tue 12/15 (full ep, placeholder), Mon 12/21, Mon 12/28, Wed 12/30, Mon 1/04, Wed 1/06, Mon 1/11, Wed 1/13, Tue 1/19 (full ep, placeholder), Mon 1/25. The Ep 42 clip drip is Mon+Wed, with the full-episode slot on Tuesdays.
- The posting rule is therefore "weekly or twice weekly, Monday/Tuesday/Wednesday, one clip per date, one full episode per week on Tuesday." The VA's real time of day is unknown.

### 2.3 The 12 rows with posting date >= 2026-12-05

Sheet row numbers are the 1-based row in the `2026` tab.

| Row | Date | Day | Episode / clip | Guest | Clip description | Post text | YouTube Clip Link | Full episode link | Planned Asana tasks |
|---|---|---|---|---|---|---|---|---|---|
| 53 | 2026-12-07 | Mon | Ep 42 / clip 11 | Tanya Bragin | yes (122 chars) | yes | no | yes | 3 clip tasks |
| 54 | 2026-12-09 | Wed | Ep 42 / clip 12 | Tanya Bragin | yes (167) | yes | no | yes | 3 |
| 55 | 2026-12-15 | Tue | Ep "54" / Full Episode | (none) | no | "HOLD FOR EPISODE 52" | no | no | 1 blocked placeholder |
| 56 | 2026-12-21 | Mon | Ep 42 / clip 13 | Tanya Bragin | yes (176) | yes | no | yes | 3 |
| 57 | 2026-12-28 | Mon | Ep 42 / clip 14 | Tanya Bragin | yes (68) | yes | no | yes | 3 |
| 58 | 2026-12-30 | Wed | Ep 42 / clip 15 | Tanya Bragin | yes (156) | yes | no | yes | 3 |
| 59 | 2027-01-04 | Mon | Ep 42 / clip 16 | Tanya Bragin | yes (145) | yes | no | yes | 3 |
| 60 | 2027-01-06 | Wed | Ep 42 / clip 17 | Tanya Bragin | yes (152) | yes | no | yes | 3 |
| 61 | 2027-01-11 | Mon | Ep 42 / clip 18 | Tanya Bragin | yes (101) | yes | no | yes | 3 |
| 62 | 2027-01-13 | Wed | Ep 42 / clip 19 | Tanya Bragin | yes (89) | yes | no | yes | 3 |
| 63 | 2027-01-19 | Tue | Ep "55" / Full Episode | (none) | no | "HOLD FOR EPISODE 53" | no | no | 1 blocked placeholder |
| 64 | 2027-01-25 | Mon | Ep 42 / clip 20 | Tanya Bragin | yes (103) | yes | no | yes | 3 |

- **None of the 12 has a platform URL filled.** The absence of a YouTube Clip Link is consistent with "not yet uploaded", but a YouTube video scheduled in YouTube Studio already has a video id, and the VA may not have pasted it back. So the empty column does not prove nothing is scheduled.
- Ep 42 clips 1–10 (2026-10-05 through 2026-11-11) are all in the past and all have a YouTube Clip Link. The 20-clip drip for Ep 42 began 2026-10-05.

### 2.4 Data-quality issues in the sheet

1. Ep 45 Full Episode appears twice (2026 rows 12 on 3/17 and 19 on 5/5), both with Spotify filled. Episode Metadata says Ep 45 is 2026-05-03.
2. Two clip dates each carry two clips in 2026: 2026-05-12 (ep 40 clips 7 and 9) and 2026-05-19 (ep 40 clips 8 and 10). Rows 21–23 are out of order. Possible typos or double slots.
3. 2025-02-11 has two clips (ep 32 clips 5 and 6).
4. HOLD placeholders: rows 55 and 63 are labelled `ep 54` and `ep 55` but their text says "HOLD FOR EPISODE 52" and "53". Row 16 (`HOLD FOR EPISODE 46`) is dated 2026-04-14, which is stale.
5. Episode Metadata date vs Full Episode row date: ep 38 (meta 2025-01-31, row 2025-02-04), ep 40 (2025-07-17 vs 2025-07-22), ep 41 (2025-09-01 vs 2025-09-09), ep 42 (2025-10-12 vs 2025-10-14), ep 43 (2026-01-05 vs 2026-01-06), ep 44 (2026-02-18 vs 2026-02-17), ep 45 (2026-05-03 vs 3/17 and 5/5). So the sheet's dates are not authoritative for episode release dates.
6. Ep 46 has **no row** in the VA sheet. Its release is `posting_date: 2026-12-08` (a Tuesday) in `episodes/Episode46/SIB_E46_metadata.yaml`, with the release state `publish_at: 2026-12-08T07:00`. The Tuesday slot is therefore not in the VA's schedule.
7. Ep 45 clips are not in the VA sheet at all. `episodes/Episode45/SIB_E45_metadata.yaml` has 12 clip records with timestamps and descriptions, and every link field (`youtube`, `posted_tiktok`, `posted_linkedin`, `posted_twitter`) is empty. Either these clips were never posted, or they were posted without being recorded anywhere. This needs an answer before any import.

## 3. Pipeline findings (raw)

### 3.1 What the pipeline knows per clip (`scripts/podcast_lib/clip_yaml.py`, `clips_sheet.py`)

Per-clip record in `episodes/EpNN/SIB_E<NN>_metadata.yaml` under `clips[]`:

| Field | Meaning | Filled by |
|---|---|---|
| `number` | int clip number | per-episode Drive sheet `Episode_NN_clips` |
| `timestamp_start`, `timestamp_end` | `HH:MM:SS` in the master video | sheet (`parse_timestamp`) |
| `quote_starts_with`, `quote_ends_with` | quote bounds | sheet |
| `description` | clip description | sheet |
| `overlay_text` | on-screen text | sheet |
| `links` | `{youtube, posted_tiktok, posted_linkedin, posted_twitter}` | empty in every episode YAML read (Ep 45, Ep 46); no writer found in the code paths I read (not an exhaustive audit) |
| `drafts_pending` / `drafts` | per-platform text (model output pending; reviewed live) | `posts --drafts`, `posts --promote` |
| `drafts_reviewed_sha256` | digest binding a review to exact text | `record_review` |
| `drafts_previous_<UTC stamp>` | replaced live text, never overwritten | `apply_promotion --replace` |

Per-clip data the pipeline **does not** hold: posting date, posting time, schedule status, scheduler id, live URL per platform (the `links` fields exist but are not populated by the code), or who posted it. The release design (open item 7) says clip publishing state is not tracked in v1.

Episode 46 metadata: `clips: []` (not yet populated). Episode 45 metadata: 12 clips, no drafts, no links. All other episode folders: no clips.

### 3.2 Release state (`episodes/Episode46/SIB_E46_release_state.json`)

- Facts: `publish_at`, `youtube_publish_at`, `baseline_item_count` (47), `baseline_guids`.
- Steps (14): `transcribe`, `clips`, `social_drafts`, `thumbnails`, `guest_page`, `youtube_publish`, `youtube_wait_public`, `spotify_publish`, `wait_anchor_feed`, `episode_page`, `site_deploy`, `wait_amplify_build`, `verify_podtrac_feed` (13 steps: `episode_socials` was removed, since full episodes get no announcement). Statuses: `pending | running | waiting | blocked | blocked_on_user | done | failed`.
- Events file is append-only JSONL.
- Time zone: naive times mean America/New_York (`youtube_studio.py` `SHOW_ZONE`, `buffer_client.eastern_due_at`).

### 3.3 Scheduling clients that can publish (double-posting exposure)

- `scripts/podcast_lib/postiz.py`: **removed** (deleted in the working tree). It was the Postiz public API client used by the old `publish-*` commands.
- `scripts/podcast_lib/buffer_client.py`: Buffer MCP client with `READ_TOOLS = {get_account, list_channels, get_channel, list_posts, get_post}` and `WRITE_TOOLS = {create_post}`. Writes are never retried; the design says to `list_posts` before acting after an unknown outcome.
- Env key **names** present in `scripts/podcast_lib/.env`: `HF_TOKEN`, `SPOTIFY_EMAIL`, `SPOTIFY_PASSWORD`, `BUFFER_API_KEY`, `ASANA_PAT`. Values not read or printed.
- I did not verify whether `publish-clip-socials` checks for an existing post before creating one. Not audited; open question.

## 4. Proposal

### (a) Asana task model

**Project:** the existing SIB project. Sections carry status; parent/subtask carry grouping; completion means posted or done.

Sections (created by API, free-tier OK in principle; to verify):
- `Episodes`: one parent per episode release or episode clip series.
- `Needs verification`: imported VA rows until the user confirms a native schedule.
- `Scheduled`: confirmed scheduled, in a native tool or in our scheduler.
- `Posted`: posted. Tasks are also completed.
- `Blocked`: waiting on an input (episode not recorded, hold placeholder, missing time of day, missing link).

Task types:

1. **Episode release parent**: name `EP46 release · Jenny White · 2026-12-08 ET`. Notes: marker, guest, `publish_at`, Spotify and YouTube links when known. Subtasks are the 14 release steps, named `EP46 · <step>`. Subtask completion mirrors step `done`. Steps tied to a `publish_at` / `youtube_publish_at` fact carry a due date.
2. **Clip-series parent** for episodes that are clip-only (Ep 42): name `EP42 clips · Tanya Bragin`. Subtasks are clip-platform tasks.
3. **Clip-platform post task**, one per clip per platform variant: name `EP42 C11 · YouTube Short · 2026-12-07`. Platforms: `YouTube Short`, `TikTok`, `LinkedIn`, `X` (X only if the row has Twitter text; none in 2026). Due: date-only (`due_on`) until a time of day is confirmed, then `due_at` in UTC converted from America/New_York. Notes contain:
   - first line: `sib-key: ep42/clip11/youtube` (idempotency marker, see (c))
   - "Post text" (the exact sheet text for that platform, verbatim)
   - "Clip description", "Full episode: <link>", "YouTube clip: <link or blank>"
   - no tokens, no emails, no `.env` content, no credential-bearing URLs.
4. **Blocked placeholder** for `HOLD` full-episode rows: name `EP54 Full Episode · HOLD`, section `Blocked`, no due date, notes say what is missing.

Mapping of VA rows to tasks:
- One clip row (ep, clip, date) → up to 3 clip-platform tasks (YouTube Short, TikTok, LinkedIn), all with the same text. The VA sends one text to three platforms, so the text is duplicated across the three tasks by design. The duplicated text is cheap, and each task can then be completed or rescheduled on its own.
- One Full Episode row → the episode parent's release date, or a blocked placeholder if the episode does not exist yet.
- Past rows (before 2026-12-05): **not imported**. They are history, already reflected in the sheet, and would clutter a tracker. Optional later as completed `Posted` tasks.

Labels: free-tier tags (none exist). Proposed tags `platform:youtube`, `platform:tiktok`, `platform:linkedin`, `platform:x`, if filtering is wanted. Tag creation not tested.

### (b) Fields to create

| Need | Free plan (today) | Paid plan |
|---|---|---|
| Status | Section (above) | Enum custom field `Status` |
| Platform | Tag or name suffix | Enum custom field `Platform` (YouTube Short, TikTok, LinkedIn, X) |
| Idempotency key | `sib-key:` line in notes | Text custom field `External key` (preferred, searchable) |
| Posting date | `due_on` | Date field, or `due_on` |
| Episode / clip number | In the name and marker | Number fields |
| Live URL | Notes | Text custom field `Live URL` |

What the PAT can and cannot create:
- Read: project, sections, tasks, memberships, tags. Yes (verified).
- Custom fields and custom field settings: **no on free**. 402, verified on read. Create is expected to fail the same way; not tested, and I did not attempt it.
- Sections, tasks, subtasks, tags: expected to work on free; not tested. Confirm in phase 2 with a single write on a throwaway name, after the user approves.
- If the user upgrades, the PAT user is the owner, so creating custom fields should be possible. Unverified.

### (c) How the release engine updates Asana

- **Source of truth stays the state file** (`SIB_E<NN>_release_state.json`) and the metadata YAML. Asana is a projection. Asana gids are cached under `facts.asana` in the state file, and everything can be re-derived from the marker.
- **`asana_client.py`** modelled on `buffer_client.py`: `httpx`; base `https://app.asana.com/api/1.0`; bearer token read from `scripts/podcast_lib/.env` in-process only; an explicit `READ` and `WRITE` method allowlist; `_scrub` on every exception; 429 backoff for reads only.
- **Idempotent upsert** `ensure_task(key, parent, name, notes, section, due, completed)`: list project tasks (opt_fields: `name,notes,completed,due_on,due_at,parent.gid,memberships.section.gid`), index by marker in the first line of notes, then create if absent, or update only the fields that differ. Two tasks with the same marker → refuse and report.
- **Writes are never auto-retried.** On timeout or 5xx for a create, re-list by marker before doing anything (the marker is in the body, so a retry after a successful create would otherwise duplicate).
- **Dry-run is the default.** `podcast release asana sync EP` prints the plan (create / update / no-op per task) and exits. `--apply` performs writes. The same for import (see (d)).
- **Every write is logged** to an append-only file, `episodes/EpNN/SIB_E<NN>_asana.events.jsonl`: `at`, `op`, `gid`, `key`, names of changed fields. No bodies, no tokens. No human gate for Asana writes, per the request, but logging is mandatory.
- **Asana errors do not fail a release step.** They record `asana_last_error` (redacted via `release/redact.py`) and continue. The engine never reads task state from Asana to decide anything.
- **Secrets:** the PAT never goes into task names, notes, logs, argv, or exceptions. Tests use a sentinel token and assert it appears in no output.
- Asana never posts. It is tracking only, so it cannot cause a double post by itself.

### (d) Importing the 12 future VA rows

1. Read the `2026` tab (read-only `gws sheets values get`, Gmail config).
2. Select rows with posting date >= the cutoff (default 2026-12-05). Parse `M/D/YYYY`.
3. Dedup key: `va:<episode>/<clip>/<posting date>/<platform>`, with `clip` = `clip11` or `full`. No row numbers in the key, since rows move.
4. **Preview first:** print the table of 12 rows → proposed tasks (30 clip-platform tasks: 10 clip rows × 3; 2 blocked placeholders; no X tasks since no Twitter text). Also print rows skipped and why.
5. Apply only after the user approves the preview. Creates land in **"Needs verification"**, never "Scheduled".
6. Re-run should make 0 writes (idempotency check).
7. Due dates are date-only until the user gives a time of day.

Blocking questions before apply: see section 5.

### (e) Double-posting risk

Three possible states for each of the 12 rows, and the plan treats them differently:
1. Already scheduled natively by the VA (YouTube Studio scheduled video, TikTok scheduled post, LinkedIn scheduled post). Asana should say "Scheduled", not create a second post.
2. Already scheduled in Buffer by our pipeline (for example by `publish-clip` or `publish-clip-socials`). Not checked.
3. Not scheduled anywhere. Then the VA or the pipeline still has to post.

Risks:
- The VA posts natively while our pipeline posts through Buffer for the same clip. Both are real paths in the repo.
- Our pipeline's `publish-clip-socials` may not check for an existing post (not audited).
- Ep 45's 12 clip records have empty link fields. If they were posted by any path, that is not recorded.

Verification checklist (user, manual, read-only on each platform):
- [ ] YouTube Studio → Content → Scheduled/Public: look for Shorts for Ep 42 clips 11–20 (dates above), and any Ep 54/55 uploads.
- [ ] TikTok (native scheduler / drafts): any scheduled post for these dates.
- [ ] LinkedIn: scheduled posts for these dates, and whether the Ep 42 clip text is already live.
- [ ] Buffer queue (`list_posts`, read-only): any post for these dates.
- [ ] Ep 45 clips: were any posted? Via which path?

Optional read-only checks (need the user's explicit OK before I run them): Buffer `list_posts`. Neither was done in discovery.

Guard for the future (independent of the answers): one scheduler per clip. Record the chosen scheduler in the Asana task notes and in the state file. Never schedule a clip whose task is already in `Scheduled` or `Posted`.

Questions for the user:
1. For each of the 12 rows, is the post already scheduled natively, in Buffer, or not at all?
2. Who posts Ep 42 clips 11–20 from now on: the VA, or our pipeline? Pick one.
3. Is TikTok still posted? The TikTok URL column was last filled on 2024-06-24 (ep 32 clip 1); every row after that is blank. LinkedIn URL was last filled 2025-09-02.
4. Is X/Twitter dropped? Last Twitter text 2025-08-12.

### (f) Phases

- **P0. Decisions (user):** stay on free plan (no custom fields) or upgrade; time of day per platform (Eastern); X in or out; who posts the 12 rows; whether Ep 45 clips were posted; Ep 46 Tuesday slot; whether the VA gets Asana access.
- **P1. Verify (user + read-only checks):** the checklist in (e). Result: each of the 12 rows gets a status (`Scheduled`, `Needs verification`, `Blocked`).
- **P2. `asana_client.py`:** GET and write allowlist, scrub, 429 read backoff, no write retry. Tests with `httpx.MockTransport` (no network): upsert idempotency, duplicate-marker refusal, timeout-then-reconcile, sentinel token never in output or log, dry-run performs zero writes.
- **P3. Project scaffolding (apply after P0):** create the five sections. Create tags only if wanted. One approved write on a throwaway name first to confirm the free plan allows sections and tasks.
- **P4. Import the 12 VA rows (dry-run, then apply):** expect 30 clip-platform tasks plus 2 blocked placeholders; re-run with 0 writes.
- **P5. Release-engine hooks:** episode parent + 14 step subtasks for Ep 46; step transitions complete subtasks; `clips` done creates clip tasks from `clips[]` (Ep 46 once populated). Asana errors never fail a step.
- **P6. Docs and skill:** add an Asana section to `sib-release-episode` and `sib-publish-clips`; record the decision with `cco knowledge store`.

Tests per phase follow the repo's pattern (pytest, mocked transport). No live Asana writes in CI.

## 5. Open questions for the user

1. **Plan tier:** stay free (no custom fields) or upgrade?
2. **Time of day:** the VA sheet has dates only. What time should each platform post (Eastern)?
3. **Scheduling state of the 12 rows** (section 4e checklist). Native, Buffer, or nothing?
4. **Single scheduler:** VA or our pipeline for Ep 42 clips 11–20 going forward?
5. **X/Twitter:** still in scope? Last text 2025-08-12.
6. **TikTok and LinkedIn:** still posted by the VA? URL columns are empty for 2026.
7. **Ep 46 Tuesday 2026-12-08:** VA's full-episode slot? The release publishes that day, but the sheet has no Ep 46 row.
8. **HOLD rows 55 and 63:** are Ep 54 and Ep 55 real? The labels disagree with their hold text (52, 53).
9. **Ep 45 clips:** 12 clip records with no links, not in the VA sheet. Posted or not?
10. **Duplicates and typos in the sheet:** Ep 45 Full Episode twice (3/17 and 5/5); 2026-05-12 and 2026-05-19 with two clips each; 2025-02-11 with two clips. Which rows are right?
11. **Episode dates:** should the Episode Metadata date or the sheet date win? They disagree on 7 episodes (section 2.4).
12. **VA access:** should Joanna (or the VA) be invited to the SIB project? The PAT user is the only member today.
13. **`publish-clip-socials` duplicate guard:** does it already refuse a clip that was posted? Not audited.

## 6. Unverified (fail loud)

- Custom field **creation** on the free plan (not attempted; read is 402).
- Whether sections, tags, subtasks, and `due_at` (time of day) work on the free plan for writes or UI. Only reads were tested.
- Rate-limit numbers: no rate-limit headers were returned; the 150/min figure is from memory of the documentation.
- The exact `create_post` behaviour in Buffer scheduling, and whether Buffer checks for duplicates. Not tested.
- The VA's real posting time of day.
- Whether any of the 12 rows is already scheduled in a native tool. This needs the user's check (section 4e).

## 7. Build decisions (2026-12-05)

Built: `scripts/podcast_lib/asana_client.py`, `scripts/podcast_lib/asana_tracking.py`, skill `.claude/skills/sib-asana-tracking/SKILL.md`. Nothing has been written to Asana. `apply` has not been run.

- **Model changed from sections 4a and 4b.** One parent task per clip (`Post Episode 42 clip 11`) with eight subtasks, instead of one task per clip post. Parents for the release use the 18 subtasks listed in the build spec. Identity is the `[sib-key: ...]` marker. Sections are Episodes, Scheduled and Posted. "Needs verification" and "Blocked" are not used for these tasks.
- **TikTok removed from the clip template.** No TikTok subtask, no TikTok host allowlist entry, and no TikTok manual draft in the release. The release has manual X, Instagram and Facebook drafts only.
- **Drive host allowed.** The Drive subtask needs a URL for `verify` to pass, so `drive.google.com` is an allowed host for that subtask only. The spec's host list did not include it.
- **Spotify host allowed** for the release Spotify subtask (`open.spotify.com`).
- **URL check is per subtask.** `record-url` checks the host against the subtask's platform, which is stricter than "any known host".
- **URL is required only where a post or video exists.** `verify` requires a URL on the eight clip subtasks except verify itself, and on the release's YouTube, Spotify and LinkedIn subtasks. It does not require one on steps such as transcribe or git push, which have no public URL.
- **Due times are sent as UTC `due_at`** (`...Z`). The datetimes are America/New_York aware in code; Asana receives the UTC equivalent. Clip time is DEFAULT 07:00 until the user confirms it.
- **Clip file names.** Titles do not carry a file extension. The Drive subtask says "any video extension". Vertical YouTube is titled "Short if 3 min or under", because some vertical clips exceed 3 minutes and will not be Shorts.
- **Release step names** come from `release/steps.py` STEP names. "Live page returns 200" and "RSS contains the episode" are both mapped to `verify_podtrac_feed`, since its three HTTP status checks cover them.
- **Not implemented:** the optional `--clips-dir` that appends real file names to notes.
- **Open:** `GET /projects/{gid}/tasks` with `completed_since` is assumed to return completed tasks. Subtask listing is assumed to return completed subtasks too. Both are unverified against the live API. If either is wrong, `apply` could recreate completed tasks, so this must be checked before the first `apply --apply`.

### 7.1 Approval model and template update (user-approved, same day)

- **Sections:** Episodes, Needs approval, Scheduled, Posted. New clip parents are created in **Needs approval**. The user approves by moving a clip task to **Scheduled**, and Maggie acts only on tasks there. The release task is created in **Episodes**. Only `verify` moves a parent to **Posted**. This differs from the Maggie design doc section 7.1, which says the Mac leaves clips in Episodes; that doc needs the same update.
- **Full episodes:** YouTube and Spotify only. The three episode-announcement subtasks were removed, because the scope has no announcement post. The coverage test compares every release STEP name against the subtask mapping, so a step that is still present without a subtask fails it.
- **Clip subtask 1** is titled "Make SIB_E42_clip11H and clip11V world-readable (files already in Drive Software_in_Blue/Episode42)". No upload wording, and no file extension in the title.
- **Manifests:** the Mac writes a `<sib-manifest v1>` block into parent notes. apply keeps any such block on update, and the block is excluded from the comparison, so a re-run stays a no-op.
- **Notes:** clip notes say "default time, adjust before approving" while the time is the 07:00 DEFAULT.
- **Plan output:** totals are labelled "tasks: N" and "subtasks: M", counted separately.

### 7.2 Review fixes (2026-12-05, second review round)

- **Frozen tasks:** a parent in Scheduled or Posted, or completed, and all its subtasks are never modified by apply. They are reported as "approved or completed (not touched)". Apply does not create subtasks under them.
- **Checkpoint scope:** the first-task checkpoint runs only for a parent created in the current run.
- **Sheet markup:** VA cells containing manifest tags, a `URL:` line, or a `[sib-key:` line are refused.
- **Marker:** read from the first line of the notes only.
- **Notes comparison:** both sides are normalized (trailing whitespace and CRLF), so there is no churn.
- **Manifest:** apply keeps exactly one `<sib-manifest v1>` block, and refuses to rewrite notes that hold two.
- **Unparseable 2xx on a write:** raised as an outcome-unknown error with the re-plan wording.
- **Release notes:** "Spotify publish at" and, when set, "YouTube publish at". The local state path is no longer written into Asana.
- **Times:** local times are round-tripped through UTC. Nonexistent (spring gap) and ambiguous (fall overlap) America/New_York wall times are refused. Asana timestamps are strict ISO 8601; digits-only strings are not epochs.
- **No hardcoded schedule:** `plan` and `apply` require `--episode`, `--clips`, `--start`, `--skip-from`, `--skip-to` and `--release-episode`. A start date or clip date in the past is refused.
- **Verify:** requires each URL-bearing subtask's host to match its platform. A YouTube URL on a LinkedIn subtask is refused.
- **Mutation checks:** 13 single-line mutants of the new guards were all caught, including the checkpoint scope, DST gap and overlap, markup refusal, marker, normalization, and manifest uniqueness. One mutant pattern did not match the text and was skipped.

## Release order (2026-12-08)

The owner set the full-episode release order on 2026-12-08. It replaces the earlier rule that release subtasks mirror every `release/steps.py` STEP (the coverage test was removed). `RELEASE_SUBTASKS` is now these 11 subtasks, numbered in their names:

1. `youtube-public`: video public, URL recorded (youtube hosts). HUMAN publishes.
2. `spotify`: episode published, URL recorded (open.spotify.com). HUMAN publishes.
3. `anchor-feed`: the plain `https://anchor.fm/s/554c0a2c/podcast/rss` (what `amplify.yml` curls) has the item. Gate for 4 to 11.
4. `guest-page`: new guest only; photo `hugosite/static/img/guest/<firstlast>.jpg` is a real JPEG.
5. `episode-page`: local Hugo 0.161.1 build and `hugo server` checks (alias `/<N>`, text, guest links, YouTube id, image), then stop the server.
6. `site-deploy`: commit and push to main, only after 3 and 5.
7. `amplify-build`: Amplify deploy done; live page checks repeated on softwareinblue.com.
8. `podtrac-feed`: `https://softwareinblue.com/anchor_podtrac_rss.xml` has the item with a dts.podtrac.com enclosure.
9. `linkedin-text`: `episodes/EpisodeNN/LINKEDIN-POST-TEXT.md` checked in (carousel layout). HUMAN approves.
10. `linkedin-post`: published, URL recorded (linkedin hosts). Maggie only with the approved text.
11. `verify`: unchanged; only verify completes the parent.

Each subtask's notes carry `Done when:`, `Who:` and, where it applies, `Requires complete first:`. `SubSpec.requires` is enforced by `record-url` (a refusal, no write). Keys 1-3 and 5-8 reuse the old slugs, so a release task created with the old 17-subtask template keeps its recorded URLs: `apply` renames and re-notes those subtasks (unless completed or frozen), creates `linkedin-text` and `linkedin-post`, and leaves the old engine-step subtasks (`LEGACY_RELEASE_SUBTASKS`) untouched. `verify` does not require them. Subtasks appended to an old task are created at the end in Asana; the numbered names give the order. `plan` prints one line per release subtask with its action and changed fields. A `--release-episode` without metadata is refused.

`--release-date YYYY-MM-DD` and `--release-time HH:MM` (default 07:00, marked DEFAULT) let the release task be planned before the episode folder exists (Ep47: 2027-01-12, the second Tuesday in January). Without metadata the guest is "Guest TBD". A date that contradicts the release state's `publish_at` is refused, as is a past date or `--release-time` without `--release-date`.

Review round 1 (PR 29): subtasks 4 to 11 require `youtube-public`, `spotify` and `anchor-feed` (owner rule: YouTube public and the Anchor RSS before any Hugo push); `guest-page` carries no guest name, so a subtask completed before the metadata exists never says "Guest TBD"; the episode-page done text names `/<episode number>`. `--release-date` without `--release-time` is compared with the day of the state's `publish_at` and takes the state's time, not marked DEFAULT. Only `record-url` enforces `requires`; `verify` needs every subtask complete, so out-of-order completion of non-URL subtasks is not detected.

Review round 2 (PR 29): `linkedin-post` also requires `site-deploy`, `amplify-build` and `podtrac-feed` (the owner announces only after the public feed has the episode); the `site-deploy` done text names subtasks 1, 2, 3 and 5, matching its `requires`.

Review round 3 (PR 29): `site-deploy` also requires `guest-page` (a returning guest closes it with a comment); the `verify` subtask requires subtasks 1 to 10. Accepted limits: Spotify may publish before YouTube (the owner's order does not rank them; Anchor cannot carry the episode before Spotify publishes it), and the LinkedIn text may be drafted early (only posting is gated).

## complete-step (2026-12-08)

The owner asked for the skills to tick release steps, not a person. `complete-step` completes a non-URL release subtask (steps 3 to 9) only after its `requires` are complete in Asana and a machine check in `scripts/podcast_lib/asana_step_checks.py` passes. It then writes one `Evidence:` line in the same write. The checks are listed in the sib-asana-tracking skill.

Deviation from the request: `guest-page` and `episode-page` are checked in the working tree, not on origin/main. `site-deploy` requires both, so origin/main checks for them could only pass after the push they gate. `site-deploy` repeats both checks on origin/main.

`linkedin-text` needs `--approved-by owner`. `--legacy-obsolete` closes old-template subtasks on release tasks only. Each step's skill (sib-wait-anchor-feed, sib-guest-page, sib-site-deploy, sib-verify-podtrac-feed, sib-social-drafts, and sib-publish-site before the push) calls it when its step is done.

